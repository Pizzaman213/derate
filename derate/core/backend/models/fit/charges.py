"""What the fit gate charges beyond the model's shape.

One object rather than one keyword per fact: the measured weights, a draft
head's weights and cache, the multimodal processor cache, the prefill chunk
and what an engine holds outside its pool. Every field is a `FitRequest`
field of the same name (a test holds them to it), so a charge the gate gains
reaches every search that sizes against it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.contracts import HostRoom, SpeculativeSpec


@dataclass(frozen=True)
class GateCharges:
    weight_bytes: int | None = None
    speculative: SpeculativeSpec | None = None
    extra_replicated_bytes: int = 0
    chunk_tokens: int | None = None
    outside_pool_bytes: int = 0
    outside_pool_bytes_per_token: int = 0
    measured_kv_seq_bytes: int = 0
    measured_kv_context: int = 0
    measured_kv_source: str = ""
    load_file_bytes: int = 0
    runtime: str = "vllm"
    offload_weight_bytes: int = 0
    offload_experts_only: bool = False
    offload_kv_bytes: int = 0
    host_free_bytes: tuple[HostRoom, ...] = ()
    quantized_online: bool = False

    def kwargs(self) -> dict[str, Any]:
        """The `FitRequest` keywords, only the ones that are set."""
        out: dict[str, Any] = {}
        if self.weight_bytes:
            out["weight_bytes"] = int(self.weight_bytes)
        if self.speculative is not None:
            out["speculative"] = self.speculative
        if self.extra_replicated_bytes:
            out["extra_replicated_bytes"] = int(self.extra_replicated_bytes)
        if self.chunk_tokens:
            out["chunk_tokens"] = int(self.chunk_tokens)
        if self.outside_pool_bytes:
            out["outside_pool_bytes"] = int(self.outside_pool_bytes)
        if self.outside_pool_bytes_per_token:
            out["outside_pool_bytes_per_token"] = int(self.outside_pool_bytes_per_token)
        if self.measured_kv_seq_bytes and self.measured_kv_context:
            out["measured_kv_seq_bytes"] = int(self.measured_kv_seq_bytes)
            out["measured_kv_context"] = int(self.measured_kv_context)
            out["measured_kv_source"] = self.measured_kv_source
        if self.load_file_bytes:
            out["load_file_bytes"] = int(self.load_file_bytes)
        if self.runtime != "vllm":
            out["runtime"] = self.runtime
        for name in ("offload_weight_bytes", "offload_experts_only", "offload_kv_bytes", "quantized_online"):
            if getattr(self, name):
                out[name] = getattr(self, name)
        if self.host_free_bytes:
            out["host_free_bytes"] = self.host_free_bytes
        return out
