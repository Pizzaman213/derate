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

from backend.contracts import SpeculativeSpec


@dataclass(frozen=True)
class GateCharges:
    weight_bytes: int | None = None
    speculative: SpeculativeSpec | None = None
    extra_replicated_bytes: int = 0
    chunk_tokens: int | None = None
    outside_pool_bytes: int = 0
    outside_pool_bytes_per_token: int = 0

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
        return out
