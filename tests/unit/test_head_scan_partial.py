"""A head scan that could not look everywhere is not written down.

The scan record is keyed by model and image version and never expires, so
before this a hub outage -- every search swallowed, every resolve recorded as
a rejection -- was saved as "no heads" for that model for good.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.models.bench import head_scan
from backend.models.resolver.cache import ShapeCache
from backend.models.resolver.resolver import ModelResolver
from backend.models.resolver.types import MetadataUnavailable, ModelNotFound, RepoInaccessible
from backend.serving.gateway import capacity_api, create_app
from tests.unit.test_gateway import build_deps

DATA = Path(__file__).resolve().parents[1] / "resolver_data"
TARGET = "Qwen/Qwen3-30B-A3B"


class _Hub:
    """search_models and resolve_full, failing where a test says."""

    def __init__(self, tmp_path, *, search_fails=False, resolve_error=None):
        self._real = ModelResolver(cache=ShapeCache(directory=tmp_path / "c"))
        self.search_fails = search_fails
        self.resolve_error = resolve_error

    def search_models(self, query, limit=20, **kw):
        if self.search_fails:
            raise MetadataUnavailable("hub rate limited")
        return [{"model_id": "acme/Qwen3-30B-A3B-eagle3", "downloads": 5}]

    def resolve_full(self, model_id, *a, **kw):
        if model_id == TARGET:
            config = json.loads((DATA / "qwen3-30b-a3b.config.json").read_text())
            return self._real.resolve_config(config, TARGET)
        raise self.resolve_error or ModelNotFound("no config")


def test_a_failed_search_is_logged_and_recorded(tmp_path, caplog):
    failures: list[str] = []
    with caplog.at_level("WARNING"):
        rows = head_scan.candidates(_Hub(tmp_path, search_fails=True), TARGET, failures=failures)
    assert rows == []
    assert failures and all("rate limited" in f for f in failures)
    assert "hub search" in caplog.text


@pytest.mark.parametrize(
    "error, is_failure",
    [
        (MetadataUnavailable("hub request failed: timed out"), True),
        (MetadataUnavailable("hub rate limited"), True),
        (ConnectionError("reset"), True),
        (RepoInaccessible("HTTP 401: gated or private"), False),
        (ModelNotFound("config.json not found"), False),
    ],
)
def test_only_a_settled_resolve_failure_is_a_rejection(tmp_path, error, is_failure):
    hub = _Hub(tmp_path, resolve_error=error)
    base = hub.resolve_full(TARGET)
    failures: list[str] = []
    usable, rejected = head_scan.price(
        hub, base.shape, [{"model_id": "acme/head"}], None, failures=failures
    )
    assert usable == []
    assert bool(failures) is is_failure
    assert bool(rejected) is not is_failure


@pytest.fixture
def client_for(tmp_path, monkeypatch):
    saved: list = []
    monkeypatch.setattr(head_scan, "save_scan", lambda *a, **kw: saved.append(a))
    capacity_api._heads_cache.clear()

    def make(hub):
        deps = build_deps()
        deps.resolver = hub
        return TestClient(create_app(deps)), saved

    yield make
    capacity_api._heads_cache.clear()


def test_a_scan_during_a_hub_outage_is_answered_partial_and_not_saved(tmp_path, client_for):
    client, saved = client_for(_Hub(tmp_path, search_fails=True))
    with client:
        body = client.get("/api/models/speculative-heads", params={"model_id": TARGET}).json()
    assert body["partial"] is True
    assert body["scan_failures"]
    assert saved == []
    assert capacity_api._heads_cache.get(f"{TARGET}|12") is None  # asked again next time


def test_a_complete_scan_is_saved(tmp_path, client_for):
    client, saved = client_for(_Hub(tmp_path))
    with client:
        body = client.get("/api/models/speculative-heads", params={"model_id": TARGET}).json()
    assert body["partial"] is False and body["scan_failures"] == []
    assert len(saved) == 1
