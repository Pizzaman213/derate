"""What a repo's ``model.safetensors.index.json`` says, read once per resolve.

The index is the runtime's own list of what to open, so it answers "which
root files are the checkpoint" and "is this tensor there" without guessing
from file names -- the two questions the name rules got wrong in both
directions (a lone `gemma-2-2b-it.safetensors` duplicate counted twice,
RadixArk's `layer-*-experts-*` shards not counted at all).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .hf import ModelInfo, loaded_shards, read_local_header, safetensors_header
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


def largest_file(info: ModelInfo, weight_map: dict[str, str] | None) -> int:
    """Bytes of the biggest safetensors file a runtime reads, 0 when the hub
    sized none: what loading holds twice on a GPU that shares memory with the
    OS (`FitRequest.load_file_bytes`)."""
    files = set((weight_map or {}).values())
    if not files or not files <= set(info.file_sizes):
        files = set(loaded_shards(info.file_sizes))
    return max((info.file_sizes[name] for name in files), default=0)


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


#: The tensor-name segment of Qwen4's n-gram PLE tables. vLLM's Engram keeps
#: every tensor under it off the device (pinned host RAM, or read from the
#: checkpoint with ``disk_offload``), so a discrete card's budget must not
#: be charged for them.
HOST_TABLE_SEGMENT = ".ngram_embedding."


def host_table_bytes(
    client: Any, info: ModelInfo | None, weight_map: dict[str, str] | None, revision: str,
) -> int | None:
    """Stored bytes of the ``*.ngram_embedding.*`` tensors, read from the shard
    headers they live in. ``None`` when there are none or any header cannot be
    read: an unmeasured table is charged to the card, never guessed away."""
    if info is None or not weight_map:
        return None
    files = sorted({f for name, f in weight_map.items() if HOST_TABLE_SEGMENT in name})
    if not files:
        return None
    total = 0
    for name in files:
        try:
            prefix = client.read_range(info.model_id, name, 0, 8, revision=revision)
            length = int.from_bytes(prefix[:8], "little")
            if len(prefix) < 8 or length <= 0 or length > (64 << 20) - 8:
                return None
            header = safetensors_header(
                client.read_range(info.model_id, name, 0, 8 + length, revision=revision)
            )
            total += sum_table_bytes(header)
        except (ResolverError, ValueError, OSError):
            return None
    return total or None


def sum_table_bytes(header: dict[str, Any]) -> int:
    """Bytes of the n-gram PLE tensors one shard header describes. Raises
    ValueError on a header that does not describe them, so a caller charges
    the tables to the card rather than taking a guess off it."""
    total = 0
    for name, entry in header.items():
        if HOST_TABLE_SEGMENT not in name:
            continue
        offsets = entry.get("data_offsets") if isinstance(entry, dict) else None
        if (not isinstance(offsets, list) or len(offsets) != 2
                or not all(type(o) is int for o in offsets) or not 0 <= offsets[0] <= offsets[1]):
            raise ValueError(f"{name} has no readable data_offsets")
        total += offsets[1] - offsets[0]
    return total


def local_table_bytes(path: Path) -> int | None:
    """Bytes of the n-gram PLE tensors in a local directory's shard headers,
    over the shards a runtime loads (a duplicate ``consolidated`` file is not
    one). ``None`` when there are none or any header cannot be read."""
    total = 0
    for name in loaded_shards(p.name for p in path.glob("*.safetensors")):
        try:
            total += sum_table_bytes(read_local_header(path / name))
        except (OSError, ResolverError, ValueError):
            return None
    return total or None
