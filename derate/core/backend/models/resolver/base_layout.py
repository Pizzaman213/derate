"""A GGUF's cache layout, rotary tables and feed-forward width, read from its
base model's config.json.

vllm-gguf-plugin builds the model from that config, so it is what the engine
allocates. The GGUF header's own arrays (`cache_layout.from_gguf`) are the
fallback.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

from backend.contracts import ModelShape

from .config_map import map_config

log = logging.getLogger(__name__)


def with_base_layout(client: Any, shape: ModelShape, base: str) -> ModelShape:
    """*shape* with its cache layout taken from *base*'s config, or *shape*
    itself when the base cannot be read or describes another number of layers or
    KV heads: a card can name the wrong base, and the file is what is loaded."""
    try:
        config = client.config(base)
        mapped = map_config(config) if isinstance(config, dict) else None
    except Exception as exc:  # the header's layout stands
        log.info("no cache layout from %s's config: %s", base, exc)
        return shape
    groups = mapped.cache_layout if mapped is not None else None
    if (not groups or sum(g[1] for g in groups) != shape.num_layers
            or mapped.num_kv_heads != shape.num_kv_heads):
        return shape
    return dataclasses.replace(
        shape,
        cache_layout=groups,
        num_loops=mapped.num_loops,
        min_chunk_tokens=mapped.min_chunk_tokens,
        position_table_bytes=mapped.position_table_bytes,
        intermediate_size=mapped.intermediate_size,
        moe_layers=len(mapped.moe_layer_indices),
        bidirectional_images=mapped.bidirectional_images,
        sliding_window=mapped.sliding_window,
        layers_with_full_attention=mapped.layers_with_full_attention,
    )
