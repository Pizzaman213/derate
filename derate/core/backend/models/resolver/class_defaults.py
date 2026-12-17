"""What transformers fills in for a setting a config.json leaves out.

Saving a config drops every value equal to its class's default, so a missing
``head_dim`` is not "divide the hidden size": a published Gemma 3 12B reads as
240 wide that way, and the engine builds 256. Only families whose head width is
a fixed number are in `FIXED`. The rest do divide, which is what `config_map`
does. A missing ``layer_types`` is not "all alike" either (`CYCLE`): Qwen3-Next
as published leaves it out, and three of its four layers hold no KV at all.
"""

from __future__ import annotations

from typing import Any

from .cache_layout import MAX_LAYERS, _int

#: model_type -> (attention heads, KV heads, head width). Read off transformers
#: 5.25.1 in the pinned vLLM image: every config class was built twice more,
#: with the hidden size and then the head count doubled, and these kept their
#: head width. KV heads are None where they followed the head count. Left out:
#: encoders, and latent-attention models, whose ``head_dim`` is another thing.
FIXED: dict[str, tuple[int, int | None, int]] = {
    "afmoe": (16, None, 128), "cohere2_moe": (64, None, 128), "cosmos3_edge_text": (16, 8, 128),
    "cwm": (48, 8, 128), "ernie4_5": (16, 2, 128), "gemma": (16, 16, 256),
    "gemma2": (8, 4, 256), "gemma3_text": (8, 4, 256), "gemma3n_text": (8, 2, 256),
    "glm": (32, 2, 128), "glm4": (32, 2, 128), "gpt_oss": (64, 8, 64), "helium": (20, 20, 128),
    "hrm_text": (12, None, 128), "hy_v3": (64, 8, 128), "inkling_text": (64, 8, 128),
    "jetmoe": (32, 16, 128), "laguna": (48, 8, 128), "llama4_text": (40, 8, 128),
    "mellum": (32, 4, 128), "mimo_v2_flash": (64, 4, 192), "minicpm3": (40, 40, 32),
    "minimax_m2": (48, 8, 128), "minimax_m3_vl_text": (64, 4, 128), "ministral3": (32, 8, 128),
    "muse_glimmer_text": (32, 2, 128), "nemotron_h": (32, 8, 128),
    "openai_privacy_filter": (14, 2, 64), "paddleocr_vl_text": (16, 2, 128),
    "qwen3": (32, 32, 128), "qwen3_5_moe_text": (16, 2, 256), "qwen3_5_text": (16, 4, 256),
    "qwen3_next": (16, 2, 256), "qwen3_vl_text": (32, 32, 128), "qwen4_exp_text": (16, 2, 256),
    "seed_oss": (80, 8, 128), "solar_open": (64, 8, 128), "step3p5": (64, 8, 128),
    "t5gemma2_text": (8, 4, 256), "vaultgemma": (8, 4, 256), "zaya": (8, 2, 128),
}


_KIND = {"f": "full_attention", "s": "sliding_attention", "l": "linear_attention", "c": "conv",
         "i": "indexed_attention"}

#: model_type -> the layer kinds the class repeats when ``layer_types`` is left
#: out, read off the same image at seven layer counts. "^" holds for the first
#: layer alone and "$" for the last; "<" counts back from the end. `cache_layout`
#: knows Llama 4 itself.
CYCLE: dict[str, str] = {
    "afmoe": "sssf", "beam": "sssssf$f", "cohere2": "sssf", "cohere2_moe": "sssf", "cwm": "fsss",
    "diffusion_gemma_text": "sssssf$f", "ergo": "sssf", "exaone4": "sssf", "exaone_moe": "sssf",
    "gemma2": "sf", "gemma3": "sssssf", "gemma3_text": "sssssf", "gemma3n_text": "ssssf",
    "gemma4_text": "sssssf$f", "gemma4_unified_text": "sssssf$f", "gpt_oss": "sf", "granite_swa": "fsss",
    "granitemoe_swa": "fsss", "kolibri1": "ssssf", "kolibri1_1": "ssssi", "lfm3": "c^scfc",
    "mimo_v2_flash": "f^sssssf", "muse_glimmer_text": "<sssf", "muse_spark_text": "<sssf",
    "neomme": "sssssf$f", "olmo3": "sssf", "olmo_hybrid": "lllf", "qwen3_5_moe_text": "lllf",
    "qwen3_5_text": "lllf", "qwen3_next": "lllf", "qwen4_exp_text": "llli", "t5gemma2_text": "sssssf",
    "vaultgemma": "sf",
}

#: The key by which a class lets a config set how many layers go to each full
#: one. Any other class ignores it, so it is not read there.
_EVERY = {
    "afmoe": "global_attn_every_n_layers", "cohere2": "sliding_window_pattern",
    "cohere2_moe": "sliding_window_pattern", "ergo": "global_attention_every_n_layers",
    "exaone4": "sliding_window_pattern", "exaone_moe": "sliding_window_pattern",
    "gemma3": "sliding_window_pattern", "gemma3_text": "sliding_window_pattern",
    "qwen3_5_moe_text": "full_attention_interval", "qwen3_5_text": "full_attention_interval",
    "qwen3_next": "full_attention_interval", "qwen4_exp_text": "full_attention_interval",
    "t5gemma2_text": "sliding_window_pattern",
}
#: Keys that say the whole layout some other way, which then stands.
_SAID = ("layer_types", "hybrid_override_pattern", "layers_block_type")


def _layer_types(config: dict[str, Any], model_type: str) -> list[str] | None:
    """The kind of every layer, for a config that leaves the list out."""
    layers = _int(config.get("num_hidden_layers")) or 0
    if any(config.get(k) for k in _SAID) or not 0 < layers <= MAX_LAYERS:
        return None
    whole = config.get("full_attn_idxs")
    if model_type.startswith("lfm2") and isinstance(whole, list) and whole:
        full = {i for i in whole if isinstance(i, int)}
        return [_KIND["f" if i in full else "c"] for i in range(layers)]
    cycle = CYCLE.get(model_type)
    if cycle is None:
        return None
    key = _EVERY.get(model_type, "")
    every = _int(config.get(key, config.get(f"_{key}"))) or 0  # some classes save it as a private name
    if every > 0:
        cycle = cycle[0] * (min(every, layers + 1) - 1) + cycle[-1]
    first, _, cycle = cycle.rpartition("^")
    cycle, _, last = cycle.partition("$")
    back = cycle.startswith("<")
    cycle = cycle.lstrip("<")
    kinds = [cycle[((i - layers) if back else i) % len(cycle)] for i in range(layers)]
    kinds[0] = first or kinds[0]
    kinds[-1] = last or kinds[-1]
    return [_KIND[k] for k in kinds]


#: How deep a config nests a stack, and how many it holds. Filled without end,
#: 5 MB of small nested configs took 1.9 GB and 20 seconds to resolve. The stacks
#: named in *first* are filled before any other, so that no number of decoys
#: leaves the model's own out.
_DEPTH, _STACKS = 4, 32


def filled(
    config: dict[str, Any], names: tuple[tuple[str, ...], ...], outer_type: str = "",
    first: tuple[str, ...] = (), depth: int = 0, left: list[int] | None = None,
) -> dict[str, Any]:
    """*config* with those settings written in where it, or a config nested in
    it, leaves them out. *names* is every spelling `config_map` reads each one
    by, its own first. A nested text config may leave out its type too."""
    left = [_STACKS] if left is None else left
    model_type = str(config.get("model_type") or outer_type)
    if depth > _DEPTH or left[0] <= 0:
        return config
    left[0] -= model_type in FIXED or model_type in CYCLE or model_type.startswith("lfm2")
    out = dict(config)
    for k in [*(k for k in first if k in out), *(k for k in config if k not in first)]:
        if isinstance(out[k], dict):
            out[k] = filled(out[k], names, f"{config.get('model_type')}_text" if k == "text_config" else "",
                            first, depth + 1, left)
    if types := _layer_types(out, model_type):
        out["layer_types"] = types
        if model_type == "cwm":  # the one such class whose window is above the stand-in
            out.setdefault("sliding_window", 8192)
    known = FIXED.get(model_type)
    if known is None or not ("hidden_size" in out or "num_hidden_layers" in out):
        return out
    for spellings, value in zip(names, known):
        if value is not None and not any(k in out for k in spellings):
            out[spellings[0]] = value
    return out
