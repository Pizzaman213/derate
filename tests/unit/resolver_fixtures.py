"""Helpers the resolver tests share: corpus configs, an offline resolve, a fake weight index.

They lived in test_resolver.py, and the tests split out of it (it is at its
line budget) reached into its test classes for them. Here they are a module of
their own, so neither file depends on the other's internals.
"""

from __future__ import annotations

import json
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
