"""Helpers the resolver tests share: corpus configs, an offline resolve, a fake weight index,
a header-only GGUF writer and a hub that serves GGUF files by range.

They lived in test_resolver.py, and the tests split out of it (it is at its
line budget) reached into its test classes for them. Here they are a module of
their own, so neither file depends on the other's internals.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from backend.models.resolver import ModelResolver, ShapeCache

DATA = Path(__file__).resolve().parents[1] / "resolver_data"


def load_config(name: str) -> dict:
    return json.loads((DATA / f"{name}.config.json").read_text())


@pytest.fixture
def resolver(tmp_path) -> ModelResolver:
    """A resolver with a cache of its own, so tests never share state."""
    return ModelResolver(cache=ShapeCache(directory=tmp_path / "cache"))


def offline(resolver: ModelResolver, name: str, model_id: str, **kwargs):
    return resolver.resolve_config(load_config(name), model_id, **kwargs)


class WeightIndexHarness:
    """A corpus config resolved behind a fake hub record with chosen shard sizes."""

    class FakeClient:
        def __init__(self, config: dict, info, weight_map: dict | None = None):
            self._config = config
            self._info = info
            self._weight_map = weight_map

        def model_info(self, model_id, revision="main"):
            return self._info

        def config(self, model_id, revision="main"):
            return self._config

        def file_json(self, model_id, filename, revision="main"):
            if filename == "model.safetensors.index.json" and self._weight_map:
                return {"weight_map": self._weight_map}
            return None

    def _info(self, model_id: str, tally: int | None, files: dict[str, int]):
        from backend.models.resolver.hf import ModelInfo

        return ModelInfo(
            model_id=model_id,
            sha="a" * 40,
            siblings=tuple(files),
            safetensors={"total": tally} if tally else None,
            gguf=None,
            tags=(),
            file_sizes=files,
        )

    def _resolve(self, tmp_path, name, model_id, tally, files, dtype=None, weight_map=None):
        """*weight_map*, when given, is served as model.safetensors.index.json."""
        config = load_config(name)
        if weight_map:
            files = {**files, "model.safetensors.index.json": 1_000}
        info = self._info(model_id, tally, files)
        resolver = ModelResolver(
            client=self.FakeClient(config, info, weight_map),
            cache=ShapeCache(directory=tmp_path / "cache"),
        )
        return resolver.resolve_full(model_id, dtype)


def _gguf_string(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<Q", len(raw)) + raw


def write_gguf(path: Path, metadata: dict, tensors: list[tuple[str, tuple[int, ...], int]]) -> None:
    """Write a header-only GGUF file. Enough to exercise the reader."""
    out = bytearray(b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(metadata)))
    for key, value in metadata.items():
        out += _gguf_string(key)
        if isinstance(value, str):
            out += struct.pack("<I", 8) + _gguf_string(value)
        elif isinstance(value, bool):
            out += struct.pack("<I", 7) + struct.pack("<?", value)
        elif isinstance(value, int):
            out += struct.pack("<I", 4) + struct.pack("<I", value)
        elif isinstance(value, list) and value and all(isinstance(i, int) for i in value):
            # array of uint32, a hybrid's per-layer head counts
            out += struct.pack("<I", 9) + struct.pack("<IQ", 4, len(value))
            out += struct.pack(f"<{len(value)}I", *value)
        elif isinstance(value, list):  # array of strings, the token vocabulary
            out += struct.pack("<I", 9) + struct.pack("<IQ", 8, len(value))
            for item in value:
                out += _gguf_string(item)
        else:
            raise TypeError(f"unsupported metadata value {value!r}")
    for name, dims, ggml_type in tensors:
        out += _gguf_string(name) + struct.pack("<I", len(dims))
        out += struct.pack(f"<{len(dims)}Q", *dims)
        out += struct.pack("<IQ", ggml_type, 0)
    path.write_bytes(bytes(out))


class FilesRangeClient:
    """A hub serving GGUF blobs by filename through ``read_range``, counting
    calls; a GGUF resolve that asks for anything else is a test failure."""

    def __init__(self, files: dict[str, bytes], tags: tuple[str, ...] = (), extra: tuple[str, ...] = (),
                 configs: dict[str, dict] | None = None) -> None:
        self._files = files
        self._tags = tags
        self._extra = extra
        self._configs = configs or {}  # a BASE model's config.json, by repo id
        self.calls = 0
        self.info_calls = 0

    def read_range(self, model_id: str, filename: str, start: int, length: int) -> bytes:
        from backend.models.resolver import ModelNotFound

        self.calls += 1
        if filename not in self._files:
            raise ModelNotFound(f"{filename} not found for {model_id!r}")
        return self._files[filename][start : start + length]

    def model_info(self, model_id: str, revision: str = "main"):
        """The repository's tags and file names: a GGUF resolve reads them for
        its base model and its projector, and its sizes come from the file
        itself. *extra* names files listed but never read (a projector)."""
        from types import SimpleNamespace

        self.info_calls += 1
        return SimpleNamespace(
            tags=self._tags, siblings=(*self._files, *self._extra), pipeline_tag=None
        )

    def search(self, query: str, limit: int = 20, **_kw):
        """A hub where nobody else publishes a build of this model."""
        return []

    def config(self, model_id: str, revision: str = "main"):
        """Only a base model's, for its model_type (vLLM's plugin keys on it);
        the GGUF's own repository has none and is never asked."""
        from backend.models.resolver import ModelNotFound

        if model_id in self._configs:
            return self._configs[model_id]
        raise ModelNotFound(f"{model_id!r} has no config.json here")
