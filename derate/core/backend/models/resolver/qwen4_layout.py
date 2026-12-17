"""Checkpoint facts for the verified Qwen4 QSA/DeltaNet/PLE allocator."""
from __future__ import annotations

from .cache_layout import delta_net_parts


def from_json(value: object, layers: int) -> tuple[int, ...] | None:
    """Normalize persisted facts; a damaged profile is never ordinary attention."""
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 8
            or any(type(v) is not int or v <= 0 for v in value)):
        raise ValueError("Qwen4 cache requires eight positive integer facts")
    full, linear, _, _, _, ratio, ple, _ = value
    if full + linear != layers or ratio <= 1 or ple > layers:
        raise ValueError("Qwen4 cache has inconsistent trunk layers or compression ratio")
    return tuple(value)


def from_config(cfg: dict, layers: int) -> tuple[int, ...]:
    def positive(key: str) -> int:
        value = cfg.get(key)
        if type(value) is not int or value <= 0:
            raise ValueError(f"{key} must be a positive integer")
        return value

    try:
        kinds = cfg.get("layer_types")
        if (not isinstance(kinds, list) or len(kinds) != layers
                or any(k not in ("full_attention", "linear_attention") for k in kinds)
                or not all(k in kinds for k in ("full_attention", "linear_attention"))):
            raise ValueError("layer_types must describe every full/linear trunk layer")
        kh, vh, kd, vd, kernel = (positive(k) for k in (
            "linear_num_key_heads", "linear_num_value_heads", "linear_key_head_dim",
            "linear_value_head_dim", "linear_conv_kernel_dim"))
        if vh % kh or kernel <= 1:
            raise ValueError("linear value heads must divide by key heads; kernel must exceed 1")
        if (cfg.get("dtype", cfg.get("torch_dtype")) not in ("bf16", "bfloat16")
                or cfg.get("mamba_ssm_cache_dtype", cfg.get("mamba_ssm_dtype")) not in ("fp32", "float32")):
            raise ValueError("BF16 compute and FP32 temporal state are required")
        head, ratio, heads = (positive(k) for k in (
            "indexer_head_dim", "indexer_compress_ratio", "indexer_kv_heads"))
        rope = cfg.get("rope_parameters")
        sections = rope.get("mrope_section") if isinstance(rope, dict) else None
        if (ratio <= 1 or heads != 1 or not isinstance(sections, (list, tuple))
                or len(sections) != 3 or any(type(v) is not int or v <= 0 for v in sections)):
            raise ValueError("indexer requires compression >1, one KV head and three mrope axes")
        ids = cfg.get("ple_layer_ids")
        if (not isinstance(ids, (list, tuple)) or not ids
                or any(type(v) is not int or not 1 <= v <= layers for v in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("ple_layer_ids must be distinct one-based trunk layers")
        hidden, hc, ngram, ple_kernel = (positive(k) for k in (
            "hidden_size", "hc_count", "ngram_size", "ple_conv_kernel_size"))
        if ple_kernel <= 1:
            raise ValueError("PLE convolution kernel must exceed 1")
        conv, temporal = delta_net_parts(kh, vh, kd, vd, kernel)
        conv, temporal = conv * 2, temporal * 4
        ple = hidden * hc * (ple_kernel - 1) * ngram * 2
        return (kinds.count("full_attention"), kinds.count("linear_attention"),
                conv, temporal, head, ratio, len(ids), ple)
    except (TypeError, ValueError) as exc:
        raise KeyError(f"cannot budget Qwen4 cache: {exc}") from exc
