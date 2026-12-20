"""Find versions: the registry search, the pin_only row, and the three routes.

The registries are a scripted ``fetch`` -- nothing here touches the network.
The rule under test is CLAUDE.md's "an engine's image is a pinned, proved
release, never a tag somebody typed": a found tag is written only as it was
read back from the registry, as a ``pin_only`` row that `catalog.select`
never picks, so it reaches a launch only through a pin job.
"""

from __future__ import annotations

import http.client
import json

import pytest

from backend.models.Drate_infrince import catalog, upstream
from backend.models.Drate_infrince.platform import Platform
from tests.unit.test_engines_api import _World

HUB_V = {
    "results": [
        {"name": "v0.35.0", "tag_last_pushed": "2026-12-09T10:00:00Z", "full_size": 11_500_000_000,
         "images": [{"architecture": "amd64"}, {"architecture": "arm64"}]},
        {"name": "v0.35.0-aarch64", "tag_last_pushed": "2026-12-09T10:00:00Z", "full_size": 1,
         "images": [{"architecture": "arm64"}]},
        {"name": "v0.35.0-efa", "tag_last_pushed": "2026-12-09T10:00:00Z", "full_size": 1, "images": []},
        {"name": "v0.34.0", "tag_last_pushed": "2026-11-16T10:00:00Z", "full_size": 11_300_000_000,
         "images": [{"architecture": "amd64"}, {"architecture": "arm64"}, {"architecture": "unknown"}]},
    ],
    "next": None,
}
HUB_NIGHTLY = {
    "results": [{"name": "nightly-" + "a" * 40, "tag_last_pushed": "2026-12-14T01:00:00Z", "full_size": 9,
                 "images": [{"architecture": "amd64"}]},
                {"name": "nightly", "tag_last_pushed": "2026-12-14T01:00:00Z", "full_size": 9, "images": []}],
    "next": None,
}


def _hub_fetch(calls):
    def fetch(url, headers):
        calls.append(url)
        if "name=nightly" in url:
            return HUB_NIGHTLY, {}
        return HUB_V, {}
    return fetch


@pytest.fixture(autouse=True)
def _fresh_cache():
    upstream.clear_cache()
    yield
    upstream.clear_cache()


def test_docker_hub_offers_releases_only_and_says_what_it_read():
    calls: list[str] = []
    body = upstream.search("vllm", fetch=_hub_fetch(calls))
    assert body["error"] is None and body["source"] == "Docker Hub vllm/vllm-openai"
    # EFA and single-arch duplicates are not this engine's releases.
    assert [r["tag"] for r in body["results"]] == ["v0.35.0", "v0.34.0"]
    first = body["results"][0]
    assert first == {"tag": "v0.35.0", "image": "vllm/vllm-openai:v0.35.0", "kind": "release", "accel": "cuda",
                     "pushed_at": "2026-12-09T10:00:00Z", "size_bytes": 11_500_000_000, "arches": ["amd64", "arm64"]}
    assert all("name=v" in u for u in calls)


def test_nightlies_only_on_request_and_only_immutable_ones():
    body = upstream.search("vllm", nightlies=True, fetch=_hub_fetch([]))
    tags = [r["tag"] for r in body["results"]]
    assert "nightly-" + "a" * 40 in tags and "nightly" not in tags  # the moving tag is not offered
    assert next(r for r in body["results"] if r["kind"] == "nightly")["arches"] == ["amd64"]


def test_a_search_is_cached_and_an_unreachable_registry_is_a_sentence():
    calls: list[str] = []
    upstream.search("vllm", fetch=_hub_fetch(calls))
    upstream.search("vllm", fetch=_hub_fetch(calls))
    assert len(calls) == 1

    def down(url, headers):
        raise OSError("network is unreachable")
    body = upstream.search("sglang", fetch=down)
    assert body["results"] == [] and body["error"].startswith("Docker Hub lmsysorg/sglang could not be read")


def test_ghcr_reads_every_page_and_states_no_time_or_size():
    pages = {
        "/tags/list?n=1000": ({"tags": ["server-b1", "server-cuda-b9", "server-vulkan-b9", "light"]},
                              {"Link": '</v2/ggml-org/llama.cpp/tags/list?n=1000&last=light>; rel="next"'}),
        "last=light": ({"tags": ["server-cuda-b10", "server-b10"]}, {}),
    }

    def fetch(url, headers):
        if "/token" in url:
            return {"token": "t"}, {}
        if "/manifests/" in url:
            return {"manifests": [{"platform": {"architecture": "amd64"}}, {"platform": {"architecture": "arm64"}}]}, {}
        return pages["last=light"] if "last=light" in url else pages["/tags/list?n=1000"]

    body = upstream.search("llamacpp", fetch=fetch)
    assert [(r["tag"], r["accel"]) for r in body["results"]] == [
        ("server-cuda-b10", "cuda"), ("server-b10", "cpu"), ("server-cuda-b9", "cuda"), ("server-b1", "cpu"),
    ]
    assert body["results"][0]["image"] == "ghcr.io/ggml-org/llama.cpp:server-cuda-b10"
    assert body["results"][0]["pushed_at"] is None and body["results"][0]["size_bytes"] is None
    assert body["results"][0]["arches"] == ["amd64", "arm64"]


def test_tts_has_nothing_to_search():
    with pytest.raises(LookupError, match="built on each node"):
        upstream.search("tts")


@pytest.mark.parametrize("link", ["<@10.0.0.5/x>", "<https://10.0.0.5/v2/x>", "<//10.0.0.5/x>"])
def test_ghcr_paging_stays_on_the_registry(link):
    """The next page is asked for with the pull token, so it may not name a host."""
    calls = []

    def fetch(url, headers):
        calls.append(url)
        if "/token" in url:
            return {"token": "t"}, {}
        return {"tags": []}, {"Link": f'{link}; rel="next"'}

    assert upstream.search("llamacpp", fetch=fetch)["error"] is None
    assert len(calls) == 2 and all(u.startswith("https://ghcr.io/") for u in calls)


def test_ghcr_follows_an_absolute_link_on_its_own_host():
    def fetch(url, headers):
        if "/token" in url:
            return {"token": "t"}, {}
        if "/manifests/" in url:
            return [], {}
        if "last=" in url:
            return {"tags": ["server-b10"]}, {}
        return {"tags": []}, {"Link": '<https://ghcr.io/v2/x/tags/list?last=a>; rel="next"'}

    body = upstream.search("llamacpp", fetch=fetch)
    assert [(r["tag"], r["arches"]) for r in body["results"]] == [("server-b10", None)]


def test_a_registry_that_cuts_off_is_an_error_not_a_raise():
    def fetch(url, headers):
        raise http.client.IncompleteRead(b"")

    assert "could not be read" in upstream.search("vllm", fetch=fetch)["error"]


def test_a_registry_that_answers_a_list_is_an_error_not_a_raise():
    assert "could not be read" in upstream.search("vllm", fetch=lambda url, headers: ([], {}))["error"]


def _row(**extra):
    return {"id": "upstream-v0.35.0", "image": "vllm/vllm-openai:v0.35.0",
            "platform": {"os": "linux", "arch": None, "accel": "cuda", "cc_min": None, "cc_max": None},
            "note": "found", **extra}


def test_a_pin_only_row_is_never_selected(tmp_path):
    catalog.add_operator_row("sglang", _row(image="lmsysorg/sglang:v1.0.0", pin_only=True), root=tmp_path)
    rows, problems = catalog.load("sglang", root=tmp_path)
    assert problems == [] and rows[-1].pin_only
    orin = Platform(os="linux", arch="arm64", accel="cuda", cc=8.7)
    # No shipped sglang row covers an Orin; the found row would, but only as a pin.
    assert rows[-1].matches(orin)
    assert catalog.select("sglang", orin, rows=rows) is None


def test_operator_rows_are_added_kept_and_removed(tmp_path):
    path = catalog.operator_path("vllm", tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"engine": "vllm", "_": "the operator's note", "rows": []}))
    catalog.add_operator_row("vllm", _row(pin_only=True), root=tmp_path)
    assert json.loads(path.read_text())["_"] == "the operator's note"
    with pytest.raises(ValueError, match="already has a release row"):
        catalog.add_operator_row("vllm", _row(pin_only=True), root=tmp_path)
    catalog.remove_operator_row("vllm", "upstream-v0.35.0", root=tmp_path)
    assert json.loads(path.read_text())["rows"] == []
    with pytest.raises(LookupError):
        catalog.remove_operator_row("vllm", "vllm-gguf-gb10", root=tmp_path)  # shipped: not removable here


def test_a_draft_that_does_not_parse_is_never_overwritten(tmp_path):
    path = catalog.operator_path("vllm", tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{ not json")
    with pytest.raises(ValueError, match="cannot be added to"):
        catalog.add_operator_row("vllm", _row(pin_only=True), root=tmp_path)
    assert path.read_text() == "{ not json"


# -- the routes -------------------------------------------------------------------


@pytest.fixture
def world(tmp_path, monkeypatch):
    def fake_search(engine, query="", *, nightlies=False, **_):
        results = [v for v in (
            {"tag": "v0.35.0", "image": "vllm/vllm-openai:v0.35.0", "kind": "release", "accel": "cuda",
             "pushed_at": "2026-12-09T10:00:00Z", "size_bytes": 1, "arches": ["amd64", "arm64"]},
            {"tag": "v0.34.0", "image": "vllm/vllm-openai:v0.34.0", "kind": "release", "accel": "cuda",
             "pushed_at": "2026-11-16T10:00:00Z", "size_bytes": 1, "arches": ["amd64", "arm64"]},
        ) if query in v["tag"]]
        if engine == "tts":
            raise LookupError("tts has no published images to search: its image is built on each node.")
        return {"engine": engine, "source": "Docker Hub vllm/vllm-openai", "results": results, "error": None}

    monkeypatch.setattr(upstream, "search", fake_search)
    return _World(tmp_path)


def test_versions_says_which_are_already_in_the_catalog(world):
    body = world.client.get("/api/engines/vllm/versions").json()
    # v0.34.0 ships as upstream-v0.34.0.
    assert [(r["tag"], r["in_catalog"]) for r in body["results"]] == [("v0.35.0", False), ("v0.34.0", True)]
    assert world.client.get("/api/engines/tts/versions").status_code == 404
    assert world.client.get("/api/engines/nope/versions").status_code == 404


def test_adding_writes_the_registry_s_own_image_as_a_pin_only_row(world):
    r = world.client.post("/api/engines/vllm/releases", json={"tag": "v0.35.0"})
    assert r.status_code == 201, r.text
    row = r.json()["row"]
    assert row["id"] == "upstream-v0.35.0" and row["image"] == "vllm/vllm-openai:v0.35.0"
    assert row["pin_only"] is True and row["shipped"] is False
    assert row["platform"] == {"os": "linux", "arch": None, "accel": "cuda", "cc_min": None, "cc_max": None}
    listed = world.client.get("/api/engines").json()["engines"][0]["rows"]
    assert listed[-1]["id"] == "upstream-v0.35.0"
    assert world.client.post("/api/engines/vllm/releases", json={"tag": "v0.35.0"}).status_code == 409


def test_a_tag_the_registry_does_not_have_is_refused(world):
    r = world.client.post("/api/engines/vllm/releases", json={"tag": "v9.9.9"})
    assert r.status_code == 404 and "has no 'v9.9.9'" in r.json()["error"]["message"]
    assert world.client.post("/api/engines/vllm/releases", json={"image": "evil/image:latest"}).status_code == 400


def test_removing_a_found_row_and_never_a_pinned_one(world):
    world.client.post("/api/engines/vllm/releases", json={"tag": "v0.35.0"})
    assert world.client.delete("/api/engines/vllm/releases/vllm-gguf-gb10").status_code == 404
    world.pins_get = world.jobs.pins.get
    world.jobs.pins.get = lambda engine: (type("P", (), {"id": "upstream-v0.35.0"})(), None)
    r = world.client.delete("/api/engines/vllm/releases/upstream-v0.35.0")
    assert r.status_code == 409 and "current pin" in r.json()["error"]["message"]
    world.jobs.pins.get = world.pins_get
    assert world.client.delete("/api/engines/vllm/releases/upstream-v0.35.0").status_code == 200
    assert all(r["id"] != "upstream-v0.35.0" for r in world.client.get("/api/engines").json()["engines"][0]["rows"])
