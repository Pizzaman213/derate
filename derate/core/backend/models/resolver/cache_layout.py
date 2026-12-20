"""What every layer of a model keeps per sequence: the one reading of a config's cache.

The fit gate's KV term used to know two kinds of layer, "full" and "windowed",
and a chain of per-family branches decided how many of each a model had.
Anything new fell through to "every layer is windowed", which is how a sweep on
2026-12-15 found five of fifteen new checkpoints priced wrong:

* Llama 4 Scout ships ``no_rope_layers: []``. transformers reads the empty list
  as "every fourth layer is a global NoPE layer" (``Llama4TextConfig``); the
  branch read it as "no global layers", charging 1.5 GiB a sequence at 128k
  tokens for a cache vLLM sizes at 7.1.
* Nanbeige4.2 runs its 22 layers twice (``num_loops: 2``) and its modeling
  code gives each pass its own cache slots: 44 layers of KV, charged as 22.
* Nemotron-H interleaves 6 attention layers with 23 Mamba and 23 MoE blocks
  (``hybrid_override_pattern``); all 52 were charged KV, and the Mamba state
  not at all.
* Gemma 4's global layers use 4 KV heads of 512 (``num_global_key_value_heads``,
  ``global_head_dim``), not the sliding layers' 16 of 256.
* RWKV-7 is a recurrent network with no KV cache, charged as 40-head attention.

So this module reads the whole layout once, as groups of layers that cache the
same thing:

``(kind, layers, kv_heads, head_dim, window, state_bytes)``

* ``full`` -- K and V for every token of the context.
* ``window`` -- K and V for at most ``window`` tokens (sliding or chunked).
* ``state`` -- a fixed ``state_bytes`` per sequence, whatever the context
  (Mamba, gated DeltaNet, short convolution, RWKV).
* ``none`` -- nothing per sequence (an MoE or MLP block in a hybrid pattern).

``num_loops`` multiplies all of it. ``fit/kv.py`` sums the groups.

A state layer whose size the config does not give is a ``stand_in``: a
4096-token window in its place, and a warning. It is its own kind because the
prefill tokens a real window reserves room for are not held by a state.

**Never guess silently.** A layer kind this module does not know is charged as
full attention -- the upper bound -- and named in a warning. A config key that
looks like it shapes the cache (a loop count, a layer pattern, a state size)
and that nothing here consumed is named too, and the cache figure is then an
estimate. The next new architecture shows up as a warning to read, not as a
number nobody questioned.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from .types import UnsupportedArchitecture

Group = tuple[str, int, int, int, int, int]
#: One layer before counting: a group without its layer count.
Slot = tuple[str, int, int, int, int]

#: ``stand_in`` is a window standing in for a state whose size was not read: the
#: engine holds a state, not scheduled tokens, so it is priced at the window
#: alone and never with the tokens in flight a real window reserves.
KINDS = ("full", "window", "stand_in", "state", "none")

#: Charged for a windowed or linear-attention layer whose window the config
#: does not name. Same figure, and same reasoning, as it always was.
STAND_IN_WINDOW = 4096

#: Keys that look like they shape the cache by name and do not. Each is read by
#: the engine for compute, never for memory held per sequence.
_INERT = frozenset({
    "chunk_size",            # Mamba2 SSD scan chunk: compute tiling, not state
    "mamba_chunk_size",
    "mamba_hidden_act",
    "mamba_proj_bias",
    "mamba_conv_bias",
    "use_mamba_kernels",
    "mamba_dt_rank",
    "time_step_limit",
    "time_step_min",
    "time_step_max",
    "time_step_floor",
    "ssm_cfg",
    "loop_loss_weights",     # training-time loss weights
    "skip_loop_final_norm",  # a norm, not a cache
    "rope_local_base_freq",
    "sliding_window_size",   # Gemma 3n duplicate of sliding_window, read when present
    "ras_window_size",       # repetition-aware sampling window (Audio8 TTS): sampling
    "seconds_per_chunk",     # Qwen3-Omni talker's audio chunking: not a cache
})

#: What a cache-shaping key looks like. Matched against config keys, never
#: values, and only reported when the value is truthy (a ``0`` or ``[]``
#: changes nothing).
_SHAPING = re.compile(
    r"loop|recur|pattern|block_type|layer_types|ssm|mamba|conv_l|chunk|"
    r"global_head|global_key_value|kv_shared|k_eq_v|window|no_rope|attn_type|linear_attn",
    re.IGNORECASE,
)


def _compressed_layers(cfg: dict[str, Any], num_layers: int, head_dim: int) -> int:
    """DeepSeek V4's compressed cache, as that many full-attention layers.

    Past its window a layer keeps one vector (not a K and a V) for every 4 or
    128 tokens, and the layers of 4 an index beside it: `get_kv_cache_config` in
    vLLM 0.35.0's `models/deepseek_v4/attention.py`. A config that names no
    ratio is read as 4 throughout, the most any layer keeps.
    """
    ratios = cfg.get("compress_ratios")
    rates = cfg.get("compress_rates")
    if not isinstance(ratios, list):
        kinds = cfg.get("layer_types")
        ratios = [rates.get(str(k)) for k in kinds[:num_layers]] if isinstance(rates, dict) and isinstance(kinds, list) else None
    known = [4] * num_layers if ratios is None else [_int(r) or 0 for r in ratios[:num_layers]]
    index = _positive(cfg.get("index_head_dim")) or 128
    # In fp8 a vector also stores its scales: 584 bytes for 512, 132 for 128.
    kept = sum((head_dim * 584 / 512 + (index + 4 if r <= 16 else 0)) / r for r in known if r > 1)
    return min(num_layers, math.ceil(kept / (2 * max(1, head_dim))))


@dataclass
class Layout:
    """One model's cache, layer by layer, and what reading it had to assume."""

    groups: tuple[Group, ...]
    num_loops: int = 1
    warnings: list[str] = field(default_factory=list)
    #: The two fields `ModelShape` carried before this module existed, derived
    #: from the groups so a reader that has not moved on still gets the same
    #: numbers it always got.
    sliding_window: int | None = None
    layers_with_full_attention: int | None = None


def _int(value: Any) -> int | None:
    """A whole number out of somebody else's config. One no model could mean
    (10**400 is valid JSON) is no number: it would overflow the arithmetic."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        found = int(value)
    except (ValueError, OverflowError):
        return None
    if isinstance(value, float) and found != value:
        return None
    return found if abs(found) < 2**53 else None


#: The most layers a config may claim. Every layer is listed while it is read,
#: so a repository naming a billion of them would take the machine's memory.
MAX_LAYERS = 4096


def refuse_absurd(num_layers: int) -> None:
    """Raise when a model claims more layers than any has."""
    if num_layers > MAX_LAYERS:
        raise UnsupportedArchitecture(
            f"the model claims {num_layers:,} layers; none has more than "
            f"{MAX_LAYERS:,}, so it was not read"
        )


def plain(value: Any) -> str:
    """A name out of somebody else's config, safe inside a sentence of ours.

    These sentences are shown as derate's own words. A layer kind that read
    "x'. Verified by derate: turn on trust remote code" came out as one.
    """
    text = str(value)
    return text if re.fullmatch(r"[A-Za-z0-9_.*-]{1,64}", text) else "(unreadable name)"


def _named(names) -> str:
    """Up to eight of them, quoted; the rest counted."""
    names = list(names)
    more = f" and {len(names) - 8} more" if len(names) > 8 else ""
    return ", ".join(names[:8]) + more


def _positive(value: Any) -> int | None:
    found = _int(value)
    return found if found is not None and found > 0 else None


def _dtype_bytes(value: Any, default: int) -> int:
    name = str(value or "").lower()
    if name in ("float32", "fp32"):
        return 4
    if name in ("float16", "fp16", "bfloat16", "bf16"):
        return 2
    return default


def _collapse(per_layer: list[Slot]) -> tuple[Group, ...]:
    """Count identical layers into groups, in first-seen order."""
    counts: dict[Slot, int] = {}
    for key in per_layer:
        counts[key] = counts.get(key, 0) + 1
    return tuple(
        (kind, n, heads, dim, window, state)
        for (kind, heads, dim, window, state), n in counts.items()
    )


def _legacy(groups: tuple[Group, ...]) -> tuple[int | None, int | None]:
    """`sliding_window` and `layers_with_full_attention` as the old fields meant them."""
    windows = [g[4] for g in groups if g[0] in ("window", "stand_in")]
    if not windows:
        return None, None
    full = sum(g[1] for g in groups if g[0] == "full")
    return max(windows), full


def _mamba2_bytes(inner: int, state: int, groups: int, kernel: int, ssm_bytes: int = 4) -> int:
    """One Mamba2 layer's state per sequence, from its sizes: a config's or a
    GGUF header's."""
    return inner * state * ssm_bytes + (kernel - 1) * (inner + 2 * groups * state) * 2


def _mamba_state(cfg: dict[str, Any], hidden: int) -> int | None:
    """Bytes one Mamba layer holds per sequence: the SSM state plus the conv state.

    Mamba2 (Nemotron-H, Bamba, Zamba2): ``heads * head_dim * state`` in the SSM
    cache dtype, plus ``(kernel - 1)`` columns of the conv input, which carries
    x and the B and C projections (``heads * head_dim + 2 * groups * state``).
    Mamba1 (Jamba, Falcon-Mamba): ``d_inner * state`` plus ``(kernel - 1) * d_inner``.
    None when the config does not say enough to compute either.
    """
    ssm_bytes = _dtype_bytes(cfg.get("mamba_ssm_cache_dtype"), 4)
    state = _positive(cfg.get("ssm_state_size")) or _positive(cfg.get("mamba_d_state")) or _positive(cfg.get("state_size"))
    kernel = _positive(cfg.get("conv_kernel")) or _positive(cfg.get("mamba_d_conv")) or _positive(cfg.get("mamba_conv_kernel"))
    heads = _positive(cfg.get("mamba_num_heads"))
    head_dim = _positive(cfg.get("mamba_head_dim"))
    if state and kernel and heads and head_dim:
        groups = _positive(cfg.get("n_groups")) or _positive(cfg.get("mamba_n_groups")) or 1
        return _mamba2_bytes(heads * head_dim, state, groups, kernel, ssm_bytes)
    expand = _positive(cfg.get("mamba_expand")) or _positive(cfg.get("expand"))
    if state and kernel and expand and hidden:
        inner = expand * hidden
        return inner * state * ssm_bytes + (kernel - 1) * inner * 2
    return None


def _conv_state(cfg: dict[str, Any], hidden: int) -> int | None:
    """A short-convolution layer (LFM2/LFM3): ``L_cache`` columns of the hidden state."""
    length = _positive(cfg.get("conv_L_cache"))
    return length * hidden * 2 if length and hidden else None


#: Tokens of one video in Gemma 4's processor, its largest input.
_WHOLE_VIDEO_TOKENS = 2496


def min_chunk_tokens(cfg: dict[str, Any]) -> int:
    """The prefill chunk vLLM raises itself to: a model whose image tokens
    attend both ways cannot have an item split across chunks, so the chunk
    holds the largest one. Read at 2,048, Gemma 4 was planned for 4 sequences
    and admitted 3.5 (spark-26af, 2026-12-15)."""
    return _WHOLE_VIDEO_TOKENS if cfg.get("use_bidirectional_attention") == "vision" else 0


def delta_net_parts(kh: int, vh: int, kd: int, vd: int, kernel: int) -> tuple[int, int]:
    """One gated DeltaNet layer's state, as ``(conv values, temporal values)``:
    ``kernel - 1`` columns of the fused q/k/v stream, and a key by value square
    per value head."""
    return (2 * kh * kd + vh * vd) * (kernel - 1), vh * kd * vd


_DELTA_NET_KEYS = (
    "linear_num_key_heads", "linear_num_value_heads", "linear_key_head_dim",
    "linear_value_head_dim", "linear_conv_kernel_dim",
)


def _delta_net_state(cfg: dict[str, Any]) -> int | None:
    """Bytes one gated DeltaNet layer holds per sequence (Qwen3-Next, Qwen3.5).

    The temporal half is stored in ``mamba_ssm_dtype`` when the config names
    one, as Qwen3.5 does, and in the model's dtype when it does not: read as
    fp32, Qwen3-Coder-Next came out 5% over what vLLM reserved, and as bf16 it
    matched (spark-26af, 2026-12-15). None when the config does not size it.
    """
    sizes = [_positive(cfg.get(key)) for key in _DELTA_NET_KEYS]
    if not all(sizes):
        return None
    conv, temporal = delta_net_parts(*sizes)
    named = cfg.get("mamba_ssm_dtype") or cfg.get("mamba_ssm_cache_dtype")
    return conv * 2 + temporal * _dtype_bytes(named, 2)


def is_rwkv(cfg: dict[str, Any]) -> bool:
    kind = str(cfg.get("model_type") or "").lower()
    version = str(cfg.get("architecture_version") or "").lower()
    return kind.startswith("rwkv") or version.startswith("rwkv")


def _rwkv_state(cfg: dict[str, Any], hidden: int, heads: int) -> int:
    """One RWKV-7 layer per sequence: each head's ``head_size`` square of fp32
    state, plus the two token-shift vectors (time mix and channel mix)."""
    head_size = _positive(cfg.get("head_size")) or _positive(cfg.get("head_dim")) or (hidden // max(1, heads))
    heads = hidden // head_size if head_size else heads
    return heads * head_size * head_size * 4 + 2 * hidden * 2


def _inkling_layers(
    cfg: dict[str, Any], num_layers: int, kv_heads: int, head_dim: int, hidden: int,
) -> list[Slot]:
    """Every cache an Inkling model keeps: one per layer, or per pass over a
    looped layer, and beside each the short convolution's state.

    vLLM stores that state as a 4-token window (`InklingConvState`): K, V and
    both sublayer outputs, rounded up to a power of two a head. It is small in
    use and large in what a prefill chunk reserves: at 8,192 tokens, 3.0 of the
    4.1 GiB a sequence of Inkling 2 Mini is counted at (spark-26af, 2026-12-20).
    """
    local = {i for i in cfg["local_layer_ids"] if type(i) is int}
    window = _positive(cfg.get("sliding_window_size")) or STAND_IN_WINDOW
    kernel = (_positive(cfg.get("sconv_kernel_size")) or 4) if cfg.get("use_sconv", True) else 0
    near = (_positive(cfg.get("swa_num_key_value_heads")) or kv_heads,
            _positive(cfg.get("swa_head_dim")) or head_dim)
    loop = cfg.get("loop_config") if isinstance(cfg.get("loop_config"), dict) else {}
    core = range(_int(loop.get("core_start")) or 0, min(num_layers, _int(loop.get("core_end")) or 0))
    passes = _positive(loop.get("num_passes")) or 1
    refuse_absurd(num_layers + (passes - 1) * len(core))
    layers: list[Slot] = []
    for i in range(num_layers):
        heads, dim = near if i in local else (kv_heads, head_dim)
        held: list[Slot] = [("window", heads, dim, window, 0) if i in local else ("full", heads, dim, 0, 0)]
        if kernel:
            width = 1 << (2 * dim + 2 * (hidden // max(1, heads)) - 1).bit_length()
            held.append(("window", heads, width // 2, kernel, 0))
        layers += held * (passes if i in core else 1)
    return layers


_BLOCK_MARKS = {
    "*": "attention", "attention": "attention", "full_attention": "attention",
    "M": "mamba", "m": "mamba", "mamba": "mamba",
    "E": "moe", "e": "moe", "moe": "moe",
    "-": "mlp", "mlp": "mlp",
}


def block_kinds(cfg: dict[str, Any]) -> list[str] | None:
    """What each layer of a one-block-per-layer hybrid holds -- `attention`,
    `mamba`, `moe` or `mlp` -- from Nemotron-H's `hybrid_override_pattern`
    or `layers_block_type`; an unknown mark is returned as itself. None when
    the config has neither. The one reading: the cache side here and the
    parameter side (`config_map._map_hybrid_blocks`) must agree on which
    layer is which, or the two describe different models."""
    pattern = cfg.get("hybrid_override_pattern")
    if isinstance(pattern, str) and pattern:
        marks: list[str] = list(pattern)
    else:
        types = cfg.get("layers_block_type")
        if not isinstance(types, list) or not types:
            return None
        marks = [str(b).lower() for b in types]
    return [_BLOCK_MARKS.get(mark, mark) for mark in marks]


def mamba_params(cfg: dict[str, Any], hidden: int) -> int:
    """Weights of one Mamba2 mixer block: the fused input projection (z, the
    x/B/C stream, dt), the depthwise convolution over x/B/C, the output
    projection and the per-head A, D and dt bias plus the gated norm. 0 when
    the config does not size it."""
    heads = _positive(cfg.get("mamba_num_heads"))
    head_dim = _positive(cfg.get("mamba_head_dim"))
    state = _positive(cfg.get("ssm_state_size") or cfg.get("state_size"))
    if not heads or not head_dim or not state:
        return 0
    inner = heads * head_dim
    groups = _positive(cfg.get("n_groups")) or 1
    kernel = _positive(cfg.get("conv_kernel")) or 4
    conv_dim = inner + 2 * groups * state
    in_proj = hidden * (inner + conv_dim + heads)
    conv = conv_dim * kernel + (conv_dim if cfg.get("use_conv_bias", True) else 0)
    return in_proj + conv + inner * hidden + 3 * heads + inner


def from_config(
    cfg: dict[str, Any],
    *,
    num_layers: int,
    kv_heads: int,
    head_dim: int,
    hidden_size: int,
    num_heads: int,
) -> Layout:
    """Read one (text) config's cache layout. Never raises on a strange value:
    an unreadable piece is charged at its upper bound and named."""
    warnings: list[str] = []
    consumed: set[str] = set()

    def take(key: str) -> Any:
        consumed.add(key)
        return cfg.get(key)

    window = _positive(take("sliding_window")) or _positive(take("attention_chunk_size"))
    take("use_sliding_window")
    global_heads = _positive(take("num_global_key_value_heads")) or kv_heads
    global_dim = _positive(take("global_head_dim")) or head_dim

    loops = 1
    raw_loops = _positive(take("num_loops"))
    if raw_loops and raw_loops > 1:
        if take("loop_share_kv_cache"):
            warnings.append(
                f"the model runs its layers {raw_loops} times and shares one KV "
                "cache across the passes; charged one pass of cache, while each "
                "token still reads the weights every pass"
            )
        else:
            loops = raw_loops

    full: Slot = ("full", global_heads, global_dim, 0, 0)
    # What a layer nobody could read is charged: the wider of the two.
    most = max(full, ("full", kv_heads, head_dim, 0, 0), key=lambda slot: slot[1] * slot[2])

    def windowed_at(w: int) -> Slot:
        return ("window", kv_heads, head_dim, w, 0)

    def stand_in(w: int) -> Slot:
        return ("stand_in", kv_heads, head_dim, w, 0)

    def windowed() -> Slot:
        if window:
            return windowed_at(window)
        if "sliding_window" in cfg:
            return ("full", kv_heads, head_dim, 0, 0)  # 0 or null: vLLM then keeps it all
        return windowed_at(STAND_IN_WINDOW)

    per_layer: list[Slot] | None = None
    unknown: dict[str, int] = {}
    stand_in_state: list[str] = []

    def listed(kinds: list, what: str) -> list:
        """One entry a layer. The layers the list says nothing about are charged
        as full attention; what it says past the last layer is not read, and a
        list of a million names was."""
        if len(kinds) != num_layers:
            warnings.append(
                f"{what} names {len(kinds)} layers and the config "
                f"{num_layers}; the missing ones are charged as full attention"
            )
        return kinds[:num_layers]

    states: dict[str, Slot] = {}

    def state_layer(kind: str, size: int | None) -> Slot:
        if kind not in states:
            states[kind] = read_state(kind, size)
        return states[kind]

    def read_state(kind: str, size: int | None) -> Slot:
        if size is None:
            stand_in_state.append(kind)
            return stand_in(STAND_IN_WINDOW)
        if kind == "linear-attention":
            consumed.update(_DELTA_NET_KEYS)
        if kind == "Mamba":
            # Everything `_mamba_state` may have read counts as read.
            consumed.update(k for k in cfg if k.startswith(("mamba_", "ssm_")))
            consumed.update(("conv_kernel", "n_groups", "expand", "state_size"))
        return ("state", 0, 0, 0, size)

    def with_state(slot: Slot) -> Slot:
        """*slot* holding a Mamba state as well as its K and V."""
        state = state_layer("Mamba", _mamba_state(cfg, hidden_size))
        return (*slot[:4], state[4])

    if is_rwkv(cfg):
        take("head_size")
        take("architecture_version")
        size = _rwkv_state(cfg, hidden_size, num_heads)
        per_layer = [("state", 0, 0, 0, size)] * num_layers
        window = None

    if str(cfg.get("model_type")).startswith("inkling") and isinstance(cfg.get("local_layer_ids"), list):
        per_layer = _inkling_layers(cfg, num_layers, kv_heads, head_dim, hidden_size)

    layer_types = take("layer_types")
    if per_layer is None and cfg.get("model_type") == "deepseek_v4":
        whole = _compressed_layers(cfg, num_layers, head_dim)
        per_layer = [full] * whole + [windowed()] * (num_layers - whole)
        warnings.append(
            "DeepSeek V4 keeps a compressed copy of the whole context; charged as "
            f"{whole} of its {num_layers} layers in full, an upper bound"
        )

    if per_layer is None and isinstance(layer_types, list) and layer_types:
        take("sliding_window_pattern")  # what the list was made from
        per_layer = []
        for raw in listed(layer_types, "layer_types"):
            kind = str(raw).lower()
            if "linear" in kind:
                take("mamba_ssm_dtype")
                take("mamba_ssm_cache_dtype")
                per_layer.append(state_layer("linear-attention", _delta_net_state(cfg)))
            elif "sliding" in kind or "chunk" in kind or "local" in kind:
                per_layer.append(windowed())
            elif "full" in kind or "global" in kind or kind == "attention":
                per_layer.append(full)
            elif kind == "hybrid":
                # Zamba2, Falcon-H1: attention and a Mamba block in one layer.
                per_layer.append(with_state(most))
            elif "mamba" in kind or "ssm" in kind:
                per_layer.append(state_layer("Mamba", _mamba_state(cfg, hidden_size)))
            elif "conv" in kind:
                take("conv_L_cache")
                per_layer.append(state_layer("convolution", _conv_state(cfg, hidden_size)))
            elif kind in ("moe", "mlp", "dense", "ffn", "feed_forward"):
                per_layer.append(("none", 0, 0, 0, 0))
            else:
                unknown[str(raw)] = unknown.get(str(raw), 0) + 1
                per_layer.append(most)
        per_layer += [most] * (num_layers - len(per_layer))
        if any(k[0] == "window" for k in per_layer) and not window:
            warnings.append(
                "config interleaves windowed attention but names no window "
                f"size; assumed {STAND_IN_WINDOW}"
            )

    take("hybrid_override_pattern")
    take("layers_block_type")
    blocks = block_kinds(cfg)
    if per_layer is None and blocks:
        per_layer = []
        for kind in listed(blocks, "the layer pattern"):
            if kind == "attention":
                per_layer.append(full)
            elif kind == "mamba":
                per_layer.append(state_layer("Mamba", _mamba_state(cfg, hidden_size)))
            elif kind in ("moe", "mlp"):
                per_layer.append(("none", 0, 0, 0, 0))
            else:
                unknown[kind] = unknown.get(kind, 0) + 1
                per_layer.append(most)
        per_layer += [most] * (num_layers - len(per_layer))
        window = None

    if per_layer is None and _positive(cfg.get("attention_chunk_size")):
        # Llama 4: chunked attention, except on the NoPE layers, which attend
        # over the whole context. A 0 in `no_rope_layers` marks one; an empty
        # list means transformers' default of every `no_rope_layer_interval`-th
        # layer (Llama4TextConfig), which is what Meta's own configs ship.
        no_rope = take("no_rope_layers")
        interval = _positive(take("no_rope_layer_interval")) or 4
        if isinstance(no_rope, list) and no_rope:
            nope = [not v for v in no_rope][:num_layers]
            nope += [False] * (num_layers - len(nope))
        else:
            nope = [(i + 1) % interval == 0 for i in range(num_layers)]
        per_layer = [full if is_nope else windowed() for is_nope in nope]

    if per_layer is None and cfg.get("use_sliding_window") is False:
        # Key present but disabled (Qwen2.5): the window and its layer count
        # describe a mode the engine does not run.
        take("max_window_layers")
        per_layer = [full] * num_layers
        window = None

    if per_layer is None and window:
        every = _positive(take("sliding_window_pattern"))
        max_window_layers = _int(take("max_window_layers"))
        if every and every > 1:
            # Every pattern-th layer is full attention.
            n_full = num_layers // every
        elif cfg.get("use_sliding_window") is True and max_window_layers is not None:
            # Qwen2 lineage: layers below max_window_layers keep full attention.
            n_full = min(max_window_layers, num_layers)
        else:
            # A bare sliding_window with no pattern: every layer is windowed
            # (Mistral 7B v0.1).
            n_full = 0
        per_layer = [full] * n_full + [windowed()] * (num_layers - n_full)

    if per_layer is None and _mamba_state(cfg, hidden_size):
        warnings.append(
            "the config sizes a Mamba state and does not say which layers hold one; "
            "each is charged attention and a state, the upper bound"
        )
        per_layer = [with_state(most)] * num_layers

    layers: list[Slot] = per_layer if per_layer is not None else [full] * num_layers

    if unknown:
        named = _named(f"'{plain(k)}' ({n} layer{'s' if n != 1 else ''})" for k, n in unknown.items())
        warnings.append(
            f"layer kind {named} is not one derate knows; charged as full "
            "attention, the upper bound"
        )
    if stand_in_state:
        kinds = " and ".join(sorted(set(stand_in_state)))
        warnings.append(
            f"the {kinds} layers' state size could not be read from the config; "
            f"each is charged as a {STAND_IN_WINDOW}-token window"
        )
    if cfg.get("attention_k_eq_v"):
        consumed.add("attention_k_eq_v")
        warnings.append(
            "attention_k_eq_v is set: the full-attention layers may cache one "
            "tensor for both K and V; charged as separate K and V, an upper "
            "bound, until a launch measures it"
        )

    unread = sorted(
        key for key, value in cfg.items()
        if key not in consumed and key not in _INERT and value
        # A draft module's own layout (`mtp_hybrid_override_pattern`) is
        # charged by the speculative term, which prices the drafted positions.
        and not key.startswith("mtp_")
        and _SHAPING.search(key)
        and (not isinstance(value, dict) or "linear_attn" in key.lower())
        # A per-layer list that says one thing of every layer splits nothing.
        and not (isinstance(value, list) and len({str(v) for v in value}) == 1)
    )
    if unread:
        names = _named(f"`{plain(k)}`" for k in unread)
        many = len(unread) > 1
        warnings.append(
            f"config key{'s' if many else ''} {names} may change the KV cache "
            f"and derate did not read {'them' if many else 'it'}, so this cache "
            "figure is an estimate"
        )

    groups = _collapse(layers)
    sliding, n_full = _legacy(groups)
    return Layout(groups, loops, warnings, sliding, n_full)


def apply(cfg: dict[str, Any], m: Any) -> None:
    """Write one config's cache reading onto its `config_map.Mapped`.

    The two older fields, `sliding_window` and `layers_with_full_attention`,
    are derived from the same reading so nothing can disagree with it.
    """
    head_dim = m.head_dim or (m.hidden_size // m.num_attention_heads if m.num_attention_heads else 0)
    layout = from_config(
        cfg,
        num_layers=m.num_layers,
        kv_heads=m.num_kv_heads,
        head_dim=head_dim,
        hidden_size=m.hidden_size,
        num_heads=m.num_attention_heads,
    )
    m.sliding_window = layout.sliding_window
    m.layers_with_full_attention = layout.layers_with_full_attention
    if m.mla_latent_dim or m.is_encoder_decoder or m.qwen4_cache is not None:
        # Another reading prices this cache (MLA in fit/kv.py, Qwen4 in
        # fit/qwen4_cache.py); this layout's sentences would describe a
        # charge nobody makes.
        if m.qwen4_cache is not None:
            # What a decode step reads of it, which has no layout to ask: the
            # full layers, and a window in place of each DeltaNet state.
            m.sliding_window = STAND_IN_WINDOW
            m.layers_with_full_attention = m.qwen4_cache[0]
        return
    m.cache_layout = layout.groups
    m.num_loops = layout.num_loops
    m.min_chunk_tokens = min_chunk_tokens(cfg)
    m.cache_warnings = tuple(layout.warnings)
    m.warnings.extend(layout.warnings)


def from_gguf(
    header: Any,
    *,
    num_layers: int,
    head_dim: int,
) -> Layout:
    """The same layout from a GGUF header, for a file with no base config.

    llama.cpp writes per-layer arrays for hybrids: ``attention.head_count_kv``
    is 0 on a layer with no attention, and ``attention.sliding_window_pattern``
    marks the windowed layers. A window with no pattern is charged as full
    attention, the upper bound, and said so: the old reading charged every
    layer as windowed, which under-charged any model that interleaves.
    """
    refuse_absurd(num_layers)
    warnings: list[str] = []
    raw_kv = header.get("attention.head_count_kv")
    heads = header.get("attention.head_count")
    window = _positive(_int(header.get("attention.sliding_window")) or 0)
    pattern = header.get("attention.sliding_window_pattern")

    def per(value: Any, i: int, default: int) -> int:
        if isinstance(value, (list, tuple)):
            return int(value[i]) if i < len(value) and value[i] is not None else default
        return int(value) if value is not None else default

    fallback_heads = per(heads, 0, 1) if not isinstance(heads, (list, tuple)) else max(int(v) for v in heads if v) if any(heads) else 1
    ssm_state = _positive(_int(header.get("ssm.state_size")) or 0)
    ssm_inner = _positive(_int(header.get("ssm.inner_size")) or 0)
    ssm_groups = _positive(_int(header.get("ssm.group_count")) or 0) or 1
    ssm_kernel = _positive(_int(header.get("ssm.conv_kernel")) or 0)
    mamba = (
        _mamba2_bytes(ssm_inner, ssm_state, ssm_groups, ssm_kernel)
        if ssm_state and ssm_inner and ssm_kernel else None
    )

    # A list with a 0 in it is the file saying which layers have no attention.
    listed = isinstance(raw_kv, (list, tuple)) and any(not v for v in raw_kv)
    per_layer: list[Slot] = []
    windowed_unknown = False
    headless_as_state = False
    for i in range(num_layers):
        kvh = per(raw_kv, i, fallback_heads)
        if kvh <= 0:
            # A layer without attention: an SSM layer or an MoE/MLP block, and
            # the header does not say which. Each is charged an SSM state when
            # the header sizes one (the upper bound), else the stand-in window.
            if mamba:
                per_layer.append(("state", 0, 0, 0, mamba))
                headless_as_state = True
            else:
                per_layer.append(("stand_in", fallback_heads, head_dim, STAND_IN_WINDOW, 0))
                windowed_unknown = True
            continue
        # Sizes of an SSM and heads on every layer (Falcon-H1) mean both at once.
        beside = mamba if mamba and not listed else 0
        if window and isinstance(pattern, (list, tuple)) and i < len(pattern) and pattern[i]:
            per_layer.append(("window", kvh, head_dim, window, beside))
        else:
            per_layer.append(("full", kvh, head_dim, 0, beside))

    if mamba and not listed:
        warnings.append(
            "GGUF header sizes an SSM state and gives every layer attention heads; "
            "each is charged both, the upper bound"
        )
    if window and not isinstance(pattern, (list, tuple)):
        warnings.append(
            f"GGUF header declares a {window}-token window but not which layers "
            "use it; charged every layer as full attention, the upper bound"
        )
    if windowed_unknown:
        warnings.append(
            "GGUF header lists layers with no attention heads and does not size "
            f"an SSM state; each is charged as a {STAND_IN_WINDOW}-token window"
        )
    if headless_as_state:
        warnings.append(
            "GGUF header does not say which layers without attention heads are "
            "SSM layers and which are MoE blocks; each is charged an SSM state, "
            "the upper bound"
        )
    groups = _collapse(per_layer)
    sliding, n_full = _legacy(groups)
    return Layout(groups, 1, warnings, sliding, n_full)


def from_json(value: object, num_layers: int) -> tuple[Group, ...] | None:
    """Normalize a persisted layout; a damaged one raises rather than becoming
    ordinary attention, the way ``qwen4_layout.from_json`` refuses."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("cache_layout must be a non-empty list of groups")
    groups: list[Group] = []
    for group in value:
        if not isinstance(group, (list, tuple)) or len(group) != 6:
            raise ValueError("each cache_layout group has six fields")
        kind, layers, heads, dim, window, state = group
        if kind not in KINDS or any(type(v) is not int or v < 0 for v in (layers, heads, dim, window, state)):
            raise ValueError(f"cache_layout group {group!r} is malformed")
        if layers == 0 or (kind in ("full", "window", "stand_in") and not (heads and dim)) or (
            kind in ("window", "stand_in") and not window
        ):
            raise ValueError(f"cache_layout group {group!r} is inconsistent")
        groups.append((kind, layers, heads, dim, window, state))
    # More than the layers is a model that keeps several caches for one
    # (`_inkling_layers`); fewer leaves a layer uncharged.
    if sum(g[1] for g in groups) < num_layers:
        raise ValueError("cache_layout does not cover every layer")
    return tuple(groups)
