"""Hub popularity fields, the search filters, and GET /api/runtimes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.serving.gateway import capacity_api, create_app
from backend.models.resolver import StubResolver as DetailResolver
from backend.models.resolver.hf import HubClient, hub_stats_from
from tests.unit.test_gateway import build_deps


@pytest.fixture(autouse=True)
def _clear_caches():
    capacity_api._search_cache.clear()
    capacity_api._hub_stats_cache.clear()
    yield
    capacity_api._search_cache.clear()
    capacity_api._hub_stats_cache.clear()


# ---- parsing -----------------------------------------------------------------


def test_stats_prefer_card_license_and_type_every_field():
    got = hub_stats_from({
        "downloads": 1200, "likes": 7, "lastModified": "2026-01-02T00:00:00.000Z",
        "cardData": {"license": "apache-2.0"}, "tags": ["license:mit"],
        "gated": "manual", "pipeline_tag": "text-generation",
    })
    assert got == {
        "downloads": 1200, "likes": 7, "last_modified": "2026-01-02T00:00:00.000Z",
        "license": "apache-2.0", "gated": True, "pipeline_tag": "text-generation",
    }


def test_stats_fall_back_to_the_license_tag_and_null_what_is_absent():
    got = hub_stats_from({"tags": ["x", "license:mit"], "gated": False, "likes": True})
    assert got["license"] == "mit"
    assert got["gated"] is False
    assert got["likes"] is None  # a bool is not a count
    assert got["downloads"] is None and got["pipeline_tag"] is None


class _Resp:
    status_code = 200

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class _Session:
    def __init__(self, data):
        self.headers: dict = {}
        self.data = data
        self.calls: list = []

    def get(self, url, timeout=None, **kw):
        self.calls.append((url, kw.get("params")))
        return _Resp(self.data)


def test_model_info_carries_the_stats():
    s = _Session({"sha": "a" * 40, "siblings": [], "downloads": 5,
                  "cardData": {"license": "llama3"}})
    info = HubClient(endpoint="https://hub", token="", session=s).model_info("o/m")
    assert info.downloads == 5 and info.license == "llama3"


def test_search_sends_author_and_pipeline_tag_only_when_given():
    s = _Session([])
    hub = HubClient(endpoint="https://hub", token="", session=s)
    hub.search("qwen", 5)
    assert "author" not in s.calls[-1][1] and "pipeline_tag" not in s.calls[-1][1]
    hub.search("qwen", 5, author="unsloth", pipeline_tag="text-generation")
    assert s.calls[-1][1]["author"] == "unsloth"
    assert s.calls[-1][1]["pipeline_tag"] == "text-generation"


# ---- routes ------------------------------------------------------------------


class _Searching(DetailResolver):
    def __init__(self):
        super().__init__()
        self.asked: list = []

    def search_models(
        self, query, limit=40, *, author=None, pipeline_tag=None, sort="downloads"
    ):
        self.asked.append((query, author, pipeline_tag))
        self.sorts = getattr(self, "sorts", []) + [sort]
        return [{"model_id": "unsloth/Qwen3-8B-GGUF", "resolved": False}]

    def hub_stats(self, model_id):
        raise RuntimeError("hub down")


@pytest.fixture()
def searching():
    deps = build_deps()
    deps.resolver = _Searching()
    with TestClient(create_app(deps)) as c:
        yield c, deps.resolver


@pytest.mark.parametrize("q, kept", [("qwen3 8b", True), ("8B qwen3", True), ("qwen3 llama", False)])
def test_search_keeps_a_hub_hit_with_every_word_in_any_order(searching, q, kept):
    """The hub answers "qwen3 8b" with Qwen3-8B. Asking for the phrase threw
    its whole answer away, because no repository id has a space in it."""
    c, _ = searching
    ids = [r["model_id"] for r in c.get("/api/models/search", params={"q": q}).json()["results"]]
    assert ("unsloth/Qwen3-8B-GGUF" in ids) is kept


@pytest.mark.parametrize("param", ["author", "task"])
def test_search_rejects_a_malformed_filter(searching, param):
    c, _ = searching
    r = c.get("/api/models/search", params={"q": "x", param: "bad name!"})
    assert r.status_code == 400
    assert param in r.json()["error"]["message"]


def test_search_forwards_filters_and_runs_with_no_query(searching):
    c, resolver = searching
    body = c.get(
        "/api/models/search", params={"author": "unsloth", "task": "text-generation"}
    ).json()
    assert resolver.asked == [("", "unsloth", "text-generation")]
    assert body["sources"]["huggingface"]["ok"] is True
    assert any(r["model_id"] == "unsloth/Qwen3-8B-GGUF" for r in body["results"])
    # A different filter is a different cache entry.
    c.get("/api/models/search", params={"author": "Qwen"})
    assert resolver.asked[-1] == ("", "Qwen", None)


def test_search_maps_sort_to_the_hubs_key(searching):
    c, resolver = searching
    assert c.get("/api/models/search", params={"q": "s", "sort": "trending"}).status_code == 200
    assert resolver.sorts[-1] == "trendingScore"
    c.get("/api/models/search", params={"q": "s", "sort": "updated"})
    assert resolver.sorts[-1] == "lastModified"
    # Same query, different sort: a different cache entry, so it asked again.
    assert len(resolver.sorts) == 2


def test_search_rejects_an_unknown_sort(searching):
    c, _ = searching
    r = c.get("/api/models/search", params={"q": "s", "sort": "x"})
    assert r.status_code == 400
    assert "sort" in r.json()["error"]["message"]


def test_an_empty_query_with_no_filter_browses_the_hub(searching):
    # The Hugging Face view opens on the hub's own top models; a guard that
    # answered "type to search" here left that view with nothing real in it.
    c, resolver = searching
    body = c.get("/api/models/search", params={"sort": "trending"}).json()
    assert resolver.asked[-1] == ("", None, None)
    assert resolver.sorts[-1] == "trendingScore"
    assert body["sources"]["huggingface"]["ok"] is True
    assert any(r["origin"] == "hub" for r in body["results"])



def test_detail_hub_is_null_when_the_hub_fails(searching):
    c, _ = searching
    r = c.get("/api/models/detail", params={"model_id": "Qwen/Qwen3-30B-A3B"})
    assert r.status_code == 200
    assert r.json()["hub"] is None


def test_runtimes_lists_every_runtime(searching, monkeypatch):
    monkeypatch.setattr(capacity_api, "_image_present", lambda image: False)
    c, _ = searching
    rows = {r["name"]: r for r in c.get("/api/runtimes").json()}
    assert set(rows) == {"vllm", "sglang", "tts", "llamacpp", "ds4"}
    assert rows["ds4"]["formats"] == ["gguf"]
    assert rows["llamacpp"]["formats"] == ["gguf"]
    assert rows["vllm"]["formats"] == ["safetensors"]
    # vLLM reads GGUF once its image's probe found vllm-gguf-plugin -- the
    # same function the quant ladder's gguf_runtimes reads.
    from backend.models.resolver import support

    monkeypatch.setattr(support, "gguf_runtimes", lambda: ["llamacpp", "vllm"])
    rows = {r["name"]: r for r in c.get("/api/runtimes").json()}
    assert rows["vllm"]["formats"] == ["safetensors", "gguf"]
    assert rows["sglang"]["formats"] == ["safetensors"]
    assert rows["vllm"]["supports"]["speculative"] is True
    assert rows["sglang"]["supports"]["speculative"] is False
    assert rows["vllm"]["kv_dtypes"] and rows["sglang"]["kv_dtypes"] == []
    # `version` is the engine's current pin's `engine_version` (null until
    # something is pinned), never a literal written into the gateway.
    assert rows["vllm"]["version"] is None and rows["tts"]["version"] is None
    from backend.models.Drate_infrince.pins import Pin
    from backend.serving.gateway.capacity_api import _runtimes_payload

    class Pinned:
        def get(self, name):
            return (Pin("r", "x/y:1", None, "0.99.0", ("linux/arm64/cuda/12.1",), "now"), None) if name == "vllm" else (None, None)

    pinned = {r["name"]: r for r in _runtimes_payload(Pinned())}
    assert pinned["vllm"]["version"] == "0.99.0" and pinned["tts"]["version"] is None
    assert "env" in rows["sglang"]["engine_options"]
    assert rows["vllm"]["nccl_tunables"]


def test_runtimes_carry_the_kv_width_the_gate_charges(searching, monkeypatch):
    monkeypatch.setattr(capacity_api, "_image_present", lambda image: False)
    c, _ = searching
    rows = {r["name"]: r for r in c.get("/api/runtimes").json()}
    widths = rows["vllm"]["kv_dtype_bytes"]
    assert widths["fp8"] == 1
    assert widths["bfloat16"] == 2
    assert "auto" not in widths  # unpriced names are absent, not guessed
    assert set(widths) <= set(rows["vllm"]["kv_dtypes"])
    assert rows["sglang"]["kv_dtype_bytes"] == {}
