"""What a repo's ``model.safetensors.index.json`` says, read once per resolve.

The index is the runtime's own list of what to open, so it answers "which
root files are the checkpoint" and "is this tensor there" without guessing
from file names -- the two questions the name rules got wrong in both
directions (a lone `gemma-2-2b-it.safetensors` duplicate counted twice,
RadixArk's `layer-*-experts-*` shards not counted at all).
"""

from __future__ import annotations

from typing import Any

from .hf import ModelInfo
from .types import ResolverError

INDEX = "model.safetensors.index.json"


def read_weight_map(client: Any, info: ModelInfo | None, revision: str) -> dict[str, str] | None:
    """The index's tensor -> file map, or ``None`` when there is no readable one."""
    if info is None or not info.has_file(INDEX):
        return None
    try:
        data = client.file_json(info.model_id, INDEX, revision=revision)
    except ResolverError:
        return None
    weight_map = data.get("weight_map") if isinstance(data, dict) else None
    if not isinstance(weight_map, dict) or not weight_map:
        return None
    return {str(k): str(v) for k, v in weight_map.items()}


def indexed_bytes(info: ModelInfo, weight_map: dict[str, str] | None) -> int | None:
    """Bytes of exactly the files the index names, when every one is sized."""
    if not weight_map:
        return None
    files = set(weight_map.values())
    if not files <= set(info.file_sizes):
        return None
    return sum(info.file_sizes[name] for name in files) or None


def drop_absent_mtp(mapped: Any, weight_map: dict[str, str] | None) -> list[str]:
    """Clear an MTP declaration the weights do not back, and say so.

    Fine-tunes saved through transformers drop the module and keep the key:
    `microsoft/Fara1.5-9B` declares `mtp_num_hidden_layers: 1` over an index
    with no `mtp.*` tensor. Charging it shaved 0.45 GB of real weights off the
    bill and offered a draft that does not exist. Only the Qwen key is checked:
    DeepSeek's MTP layer is `model.layers.<num_layers>.*`, not `mtp.*`.
    """
    if mapped.mtp_declared_by != "mtp_num_hidden_layers" or weight_map is None:
        return []
    if any(name.startswith("mtp.") or ".mtp." in name for name in weight_map):
        return []
    mapped.num_nextn_predict_layers = 0
    return [
        "config declares mtp_num_hidden_layers but the weight index holds no "
        "mtp.* tensors, so this checkpoint carries no MTP module"
    ]
