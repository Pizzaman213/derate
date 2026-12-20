"""How large vLLM's rotary position tables are for a config.

vLLM keeps a cosine and sine row for every position, for each distinct set of
rotary parameters its layers ask for, whatever context is served. The sizes
follow `get_rope` in vLLM 0.35.0 (`model_executor/layers/rotary_embedding/`).
"""

from __future__ import annotations

import json
import math
from typing import Any

from .cache_layout import _int, _positive, plain

#: The window transformers gives a config that names none, for Gemma 3 and most
#: of the models that leave it out.
ASSUMED_WINDOW = 131072
#: No real table has more rows. A stranger's config can claim any number, and
#: this many is refused for its size without overflowing the arithmetic.
MAX_ROWS = 2**34

#: The scalings whose table covers the trained window times the factor.
_STRETCHED = ("yarn", "deepseek_yarn", "deepseek_llama_scaling", "telechat3-yarn")
#: What a plain rotary block may hold for an override to replace it whole.
_PLAIN = {"rope_type", "type", "rope_theta", "factor"}
#: Attention that is told no positions: vLLM's code for them builds no table.
_NO_ROTARY = ("nemotron_h", "jamba")
_LAYER_TYPE = {"full": "full_attention", "window": "sliding_attention"}


def _number(value: Any, default: float) -> float:
    """A positive finite number out of somebody else's config."""
    try:
        found = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return found if math.isfinite(found) and found > 0 else default


def _params(cfg: dict[str, Any], kind: str) -> dict[str, Any]:
    """The rotary parameters layers of *kind* are built with."""
    both = {**_dict(cfg.get("rope_scaling")), **_dict(cfg.get("rope_parameters"))}
    if kind == "main":  # DeepSeek V4 stretches only its compressing layers
        return {"rope_theta": cfg.get("rope_theta")}
    if any(isinstance(v, dict) for v in both.values()):
        rope = dict(_dict(both.get(_LAYER_TYPE.get(kind, kind))))
    elif kind == "window" and (
            "rope_local_base_freq" in cfg or str(cfg.get("model_type")).startswith("gemma3")):
        # Gemma 3's windowed layers have plain positions of their own, and
        # transformers fills the key in where a copy of the config dropped it.
        rope = {"rope_theta": cfg.get("rope_local_base_freq", 10000.0)}
    else:
        rope = both
    for key in ("partial_rotary_factor", "original_max_position_embeddings"):
        if key in cfg:
            rope.setdefault(key, cfg[key])
    return rope


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(rope: dict[str, Any], window: int) -> float:
    kind = str(rope.get("rope_type") or rope.get("type") or "default")
    factor = _number(rope.get("factor"), 1.0)
    window = min(window, MAX_ROWS)
    original = min(_positive(rope.get("original_max_position_embeddings")) or 0, MAX_ROWS)
    rows: float = window
    if kind == "linear":
        rows = window * factor
    elif kind in _STRETCHED:
        rows = (original or window) * factor
    elif kind in ("longrope", "su"):
        rows = window + (original or window)
    if "mrope_section" in rope and kind != "openpangu":
        rows *= 4  # room for the positions of a video's frames
    return min(rows, MAX_ROWS)


def table_bytes(
    cfg: dict[str, Any], window: int | None, heads: set[tuple[str, int]], *, rope_dim: int = 0,
) -> int:
    """Bytes of every table, for layers given as ``(kind, head width)``.

    ``rope_dim`` is the width of a decoupled rotary part (DeepSeek's
    ``qk_rope_head_dim``), which then replaces the head's own.
    """
    in_fp32 = cfg.get("model_type") == "deepseek_v4"
    window = _positive(window) or ASSUMED_WINDOW
    tables: dict[str, float] = {}
    if in_fp32:
        heads = {(kind, head) for _, head in heads for kind in _v4_kinds(cfg)}
    for kind, head in heads:
        head = min(head, MAX_ROWS)
        rope = _params(cfg, kind)
        width = rope_dim or _positive(rope.get("rope_dim"))
        if not width:
            part = min(1.0, _number(rope.get("partial_rotary_factor"), 1.0))
            width = head if rope.get("rope_type") == "proportional" else int(head * part)
        # vLLM shares one table between layers that ask for the same thing.
        tables[json.dumps([width, rope], sort_keys=True, default=str)] = (
            _rows(rope, window) * width * (4 if in_fp32 else 2))
    return int(sum(tables.values()))


def _v4_kinds(cfg: dict[str, Any]) -> set[str]:
    """Which of DeepSeek V4's two tables its layers ask for: both, unless
    ``compress_ratios`` says otherwise."""
    ratios = cfg.get("compress_ratios")
    known = [_int(r) or 0 for r in ratios] if isinstance(ratios, (list, tuple)) else []
    return {"compress" if r > 1 else "main" for r in known} or {"main", "compress"}


def unplaced(cfg: dict[str, Any]) -> bool:
    """Whether the model rotates nothing. Such configs still name a theta."""
    kind = cfg.get("model_type")
    # Inkling's attention adds a learned bias per distance (`rel_extent`).
    return (kind in _NO_ROTARY or str(kind).startswith("inkling")
            or cfg.get("position_embedding_type", "rope") in ("nope", "none"))


def scaling(cfg: dict[str, Any]) -> str:
    """The RoPE scaling a config already declares, in words; "" for none.

    `rope_scaling` is the older spelling and `rope_parameters` the newer;
    Gemma 4 nests one per attention type. A type of `default` is plain RoPE.
    """
    def one(r: dict[str, Any]) -> str:
        kind = plain(r.get("rope_type") or r.get("type") or "default")
        if kind == "default":
            return ""
        factor, original = r.get("factor"), _int(r.get("original_max_position_embeddings"))
        if isinstance(factor, (int, float)) and 0 < factor < 1e6 and original:
            return f"{kind} x{factor:g} over {original:,} tokens"
        return kind

    rope = cfg.get("rope_scaling") or cfg.get("rope_parameters")
    if not isinstance(rope, dict):
        return ""
    if rope and all(isinstance(v, dict) for v in rope.values()):
        parts = [f"{plain(name)}: {one(v)}" for name, v in rope.items() if one(v)]
        return "per attention type, " + "; ".join(parts) if parts else ""
    return one(rope)


def plain_theta(root: dict[str, Any]) -> float:
    """``rope_theta``, for a model YaRN can be applied to; 0 for any other.

    ``--hf-overrides`` replaces the rotary block whole, at the top of the config:
    the caller asks only for a model whose text config is the top. A block holding
    more than a theta (per-layer settings, part of a head, a video's sections)
    would lose it.
    """
    rope = {**_dict(root.get("rope_scaling")), **_dict(root.get("rope_parameters"))}
    partial = _number(root.get("partial_rotary_factor"), 1.0) != 1.0
    if unplaced(root) or partial or set(rope) - _PLAIN or "rope_local_base_freq" in root:
        return 0.0
    theta = _number(rope.get("rope_theta", root.get("rope_theta")), 0.0)
    # Past these json writes an exponent without a point, which the launch
    # refuses after the plan was approved. Published ones run from 1e4 to 1e7.
    return theta if 1 <= theta < 1e15 else 0.0


def apply(cfg: dict[str, Any], m: Any) -> None:
    """Write one config's table size onto its `config_map.Mapped`: none for a
    model whose layers hold no attention cache, nor for an encoder-decoder."""
    if m.is_encoder_decoder or unplaced(cfg):
        return
    decoupled = m.mla_latent_dim or cfg.get("model_type") == "deepseek_v4"
    heads = ({("full", m.head_dim or m.hidden_size // max(1, m.num_attention_heads))}
             if m.cache_layout is None else {(g[0], g[3]) for g in m.cache_layout if g[3]})
    if heads and not m.max_position_embeddings:
        m.warnings.append(
            "the config states no context window; vLLM's position tables are charged for "
            f"{ASSUMED_WINDOW:,} tokens"
        )
    m.position_table_bytes = table_bytes(
        cfg, m.max_position_embeddings, heads, rope_dim=(m.qk_rope_head_dim or 64) if decoupled else 0)


def from_gguf(header: Any, groups: Any) -> int:
    """The same off a GGUF header, for a file whose base config was not read."""
    rope = {
        "rope_type": header.get("rope.scaling.type") or "default",
        "factor": header.get("rope.scaling.factor"),
        "original_max_position_embeddings": header.get("rope.scaling.original_context_length"),
    }
    if header.get("rope.dimension_sections"):
        rope["mrope_section"] = header.get("rope.dimension_sections")
    return table_bytes(
        {"model_type": header.get("general.architecture"), "rope_scaling": rope}, _int(header.get("context_length")),
        {(g[0], g[3]) for g in groups or () if g[3]})
