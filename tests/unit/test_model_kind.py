"""What a model is for, and the evidence it takes to say so.

The Models screen filters and labels by this, so a kind with nothing behind it
is a false claim on every row it reaches. Each case here is either one piece
of evidence naming a kind, or a place where there is none and the answer has
to be "unknown".
"""

from __future__ import annotations

import json
import struct

import pytest
from fastapi.testclient import TestClient

from backend.contracts import Modality
from backend.cluster.inventory import ModelInventory
from backend.cluster.inventory.api import record_payload
from backend.cluster.registry import modelcache
from backend.models.resolver import ModelResolver
from backend.models.resolver.cache import ShapeCache
from backend.models.resolver.kind import kind_for, kind_for_tag, kind_from_evidence
from backend.serving.gateway import create_app, engine_targets
from backend.serving.gateway.internal_api import _modality_of

from .resolver_fixtures import WeightIndexHarness, load_config
from .test_gateway import (
    FakeBackend,
    FakeDeployments,
    RunningBackend,
    build_deps,
    make_deployment,
)
from .test_inventory import (
    FakeCurated,
    FakeDeployment,
    FakeShape,
    cache_report,
    catalogue_row,
    node_ok,
    provider_fact,
    repo,
)

EMBEDDING_REPO = {
    "architectures": ["Qwen3ForCausalLM"],
    "pools": True,
    "pipeline_tag": "feature-extraction",
    "vision": False,
}


# -- the rule ---------------------------------------------------------------


@pytest.mark.parametrize(
    "tag,kind",
    [
        ("text-generation", "text"),
        ("image-text-to-text", "vision"),
        ("image-to-text", "vision"),
        ("text-to-speech", "speech"),
        ("automatic-speech-recognition", "transcription"),
        ("feature-extraction", "embedding"),
        ("sentence-similarity", "embedding"),
        ("text-ranking", "embedding"),
        ("text-to-image", None),
        ("", None),
        (None, None),
    ],
)
def test_the_hubs_tag_names_a_kind_or_nothing(tag, kind):
    assert kind_for_tag(tag) == kind


def test_an_embedding_model_is_not_text_because_of_its_class():
    """Qwen3-Embedding is a ``Qwen3ForCausalLM``: the class alone says it
    writes text, and it never does."""
    assert kind_for(["Qwen3ForCausalLM"]) == "text"
    assert kind_for(["Qwen3ForCausalLM"], pools=True) == "embedding"


def test_a_speech_architecture_beats_a_loose_hub_tag():
    """The hub files HuBERT-style audio encoders under feature-extraction, so
    the tag cannot outrank an architecture this build knows is speech."""
    assert (
        kind_for(["WhisperForConditionalGeneration"], pipeline_tag="feature-extraction")
        == "transcription"
    )
    assert kind_for(["ArkttsModel"]) == "speech"


def test_a_vision_tower_is_vision_until_the_publisher_says_otherwise():
    assert kind_for(["Gemma4ForConditionalGeneration"], vision=True) == "vision"
    assert kind_for(["X"], pipeline_tag="text-generation", vision=True) == "text"


def test_a_tag_this_build_has_no_kind_for_is_unknown_not_text():
    """A translation model is a ``ForCausalLM`` too. Its publisher said what
    it is, and it is not on the list, so calling it text would overrule them."""
    assert kind_for(["LlamaForCausalLM"], pipeline_tag="translation") is None


def test_nothing_is_read_from_a_name():
    assert kind_for([]) is None
    assert kind_for(["BertModel"]) is None
    assert kind_for(["LlamaForCausalLMEagle3"]) is None


# -- what a node reads off its own disk ---------------------------------------


def snapshot(tmp_path, folder, files, *, revision="abc123", ref=True):
    root = tmp_path / folder
    snap = root / "snapshots" / revision
    snap.mkdir(parents=True)
    (root / "blobs").mkdir(exist_ok=True)
    (root / "blobs" / "b0").write_bytes(b"x" * 10)
    if ref:
        (root / "refs").mkdir(exist_ok=True)
        (root / "refs" / "main").write_text(revision)
    for name, body in files.items():
        (snap / name).write_text(body)
    return snap


def evidence(tmp_path):
    return modelcache.scan(tmp_path)["repos"][0]["evidence"]


def test_a_node_reports_what_the_downloaded_files_say(tmp_path):
    snapshot(
        tmp_path,
        "models--Qwen--Qwen3-Embedding-0.6B",
        {
            "config.json": json.dumps({"architectures": ["Qwen3ForCausalLM"]}),
            "modules.json": "[]",
            "README.md": "---\nlicense: apache-2.0\npipeline_tag: feature-extraction\n---\n# x\n",
        },
    )
    assert evidence(tmp_path) == EMBEDDING_REPO


def test_a_vision_config_or_a_projector_is_vision_evidence(tmp_path):
    snapshot(
        tmp_path,
        "models--a--v",
        {"config.json": json.dumps({"architectures": ["G"], "vision_config": {"d": 1}})},
    )
    assert evidence(tmp_path)["vision"] is True
    snapshot(tmp_path / "g", "models--a--g", {"m-Q4.gguf": "", "mmproj-F16.gguf": ""})
    assert evidence(tmp_path / "g")["vision"] is True


def gguf_bytes(pairs):
    """A GGUF opening: string and uint32 metadata, then a tokenizer key that
    runs off the end of the file, as a half-read vocabulary would."""
    text = lambda s: struct.pack("<Q", len(s)) + s.encode()  # noqa: E731
    body = b"GGUF" + struct.pack("<IQQ", 3, 0, len(pairs) + 1)
    for key, value in pairs:
        body += text(key)
        body += (
            struct.pack("<I", 8) + text(value)
            if isinstance(value, str)
            else struct.pack("<II", 4, value)
        )
    return body + text("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 10**5)


def test_a_gguf_says_what_it_is_in_its_own_header(tmp_path):
    chat = snapshot(tmp_path / "c", "models--a--c", {})
    (chat / "m-Q4.gguf").write_bytes(gguf_bytes([("general.architecture", "qwen3")]))
    embed = snapshot(tmp_path / "e", "models--a--e", {})
    (embed / "m-Q4.gguf").write_bytes(
        gguf_bytes([("general.architecture", "qwen3"), ("qwen3.pooling_type", 3)])
    )
    assert kind_from_evidence(evidence(tmp_path / "c")) == "text"
    assert kind_from_evidence(evidence(tmp_path / "e")) == "embedding"


def test_a_tag_in_the_body_of_the_card_is_prose_not_metadata(tmp_path):
    snapshot(tmp_path, "models--a--b", {"README.md": "# x\npipeline_tag: text-to-speech\n"})
    assert evidence(tmp_path)["pipeline_tag"] is None


@pytest.mark.parametrize("body", ["{not json", "[]", '{"architectures": "x"}', "\x00"])
def test_files_a_stranger_wrote_never_break_the_scan(tmp_path, body):
    snapshot(tmp_path, "models--a--b", {"config.json": body, "README.md": body})
    assert evidence(tmp_path)["architectures"] == []


def test_the_revision_main_points_at_is_the_one_read(tmp_path):
    snapshot(tmp_path, "models--a--b", {"modules.json": "[]"}, revision="old", ref=False)
    snapshot(tmp_path, "models--a--b", {"config.json": "{}"}, revision="new")
    assert evidence(tmp_path)["pools"] is False


# -- what reaches the screen --------------------------------------------------


@pytest.fixture
def inv(tmp_path):
    return ModelInventory(tmp_path / "models.db")


def kinds(inv):
    return {m.model_id: record_payload(m)["kind"] for m in inv.list_models()}


def test_a_model_only_on_disk_has_a_kind(inv):
    inv.refresh_cache(
        cache_report([node_ok("a", [{**repo("org/e"), "evidence": EMBEDDING_REPO}])])
    )
    assert kinds(inv) == {"org/e": "embedding"}


def test_an_older_node_reports_no_evidence_and_the_kind_is_unknown(inv):
    inv.refresh_cache(cache_report([node_ok("a", [repo("org/m")])]))
    assert kinds(inv) == {"org/m": None}


def test_evidence_arriving_for_unchanged_bytes_is_taken(inv):
    """A node upgraded in place reports the same bytes plus its evidence. The
    digest that skips an unchanged disk must not skip that."""
    inv.refresh_cache(cache_report([node_ok("a", [repo("org/e")])]))
    inv.refresh_cache(
        cache_report([node_ok("a", [{**repo("org/e"), "evidence": EMBEDDING_REPO}])])
    )
    assert kinds(inv) == {"org/e": "embedding"}


def test_the_files_refine_a_deployment_that_only_says_text(inv):
    """Text is what a launch records when nothing told it otherwise, so it is
    the weakest evidence here rather than the first word."""
    dep = FakeDeployment("d-1", "m", FakeShape("org/e"))
    dep.modality = "text"
    inv.refresh_fast(deployments=[dep])
    assert kinds(inv) == {"org/e": "text"}
    inv.refresh_cache(
        cache_report([node_ok("a", [{**repo("org/e"), "evidence": EMBEDDING_REPO}])])
    )
    assert kinds(inv) == {"org/e": "embedding"}


def test_a_deployment_that_names_a_modality_is_believed(inv):
    dep = FakeDeployment("d-1", "m", FakeShape("org/s"))
    dep.modality = "speech"
    inv.refresh_fast(deployments=[dep])
    assert kinds(inv) == {"org/s": "speech"}


def test_a_provider_model_takes_its_published_modality(inv):
    inv.refresh_fast(
        provider_facts=[provider_fact()],
        catalogues={
            "openrouter": [
                catalogue_row("a/chat"),
                catalogue_row("a/embed", modality="embedding", enabled=False),
            ]
        },
    )
    assert kinds(inv) == {"a/chat": "text", "a/embed": "embedding"}


def test_a_curated_model_nobody_has_read_yet_is_unknown(inv):
    inv.refresh_fast(curated=[FakeCurated("org/x", "x")])
    assert kinds(inv) == {"org/x": None}


# -- what a launch records ----------------------------------------------------


class TestResolvedKind(WeightIndexHarness):
    def _resolved(self, tmp_path, *, tag, files=(), info=True):
        config = load_config("qwen3-embedding-0.6b")
        record = self._info("org/m", None, {"model.safetensors": 1_000, **dict.fromkeys(files, 1)})
        record.pipeline_tag = tag
        resolver = ModelResolver(
            client=self.FakeClient(config, record if info else None),
            cache=ShapeCache(directory=tmp_path / "cache"),
        )
        return resolver, resolver.resolve_full("org/m")

    def test_an_embedding_model_launches_as_one(self, tmp_path):
        _, res = self._resolved(tmp_path, tag="feature-extraction", files=("modules.json",))
        assert (res.kind, res.modality) == ("embedding", "embedding")
        assert _modality_of(res) is Modality.EMBEDDING

    def test_a_reranker_is_not_sent_to_the_embeddings_route(self, tmp_path):
        _, res = self._resolved(tmp_path, tag="text-ranking")
        assert (res.kind, res.modality) == ("embedding", "text")

    def test_a_vision_model_keeps_the_chat_route(self, tmp_path):
        _, res = self._resolved(tmp_path, tag="image-text-to-text")
        assert (res.kind, res.modality) == ("vision", "text")

    def test_the_cache_keeps_the_kind(self, tmp_path):
        self._resolved(tmp_path, tag="text-generation", files=("modules.json",))
        cold = ModelResolver(cache=ShapeCache(directory=tmp_path / "cache"), offline=True)
        assert cold.resolve_full("org/m").from_cache
        assert cold.known_kind("org/m") == "embedding"
        assert cold.known_kind("org/never-resolved") is None

    def test_text_is_not_claimed_when_the_hub_record_was_unreadable(self, tmp_path):
        resolver, res = self._resolved(tmp_path, tag=None, info=False)
        assert res.modality == "text"
        assert resolver.known_kind("org/m") is None


def embedding_deps(url):
    return build_deps(
        deployments=FakeDeployments(
            [make_deployment("d-1", "embed", backend_url=url, modality=Modality.EMBEDDING)]
        )
    )


def test_a_launched_embedding_model_is_listed_as_one_and_still_answers_both_routes():
    with RunningBackend(FakeBackend()) as running:
        with TestClient(create_app(embedding_deps(running.base_url))) as client:
            listed = client.get("/v1/models").json()["data"]
            assert [m["modality"] for m in listed if m["id"] == "embed"] == ["embedding"]
            assert (
                client.post("/v1/embeddings", json={"model": "embed", "input": "x"}).status_code
                == 200
            )
            chat = {"model": "embed", "messages": [{"role": "user", "content": "x"}]}
            assert client.post("/v1/chat/completions", json=chat).status_code == 200


def test_the_label_does_not_drop_an_embedding_model_from_admission(monkeypatch):
    """Admission is KV arithmetic and only audio has no KV cache. Testing for
    "is text" would have quietly stopped checking embedding deployments the
    day they were labelled."""
    with RunningBackend(FakeBackend()) as running:
        app = create_app(embedding_deps(running.base_url))
        with TestClient(app) as client:
            ctx = app.state.ctx
            checked = []
            real = ctx.admission.check
            monkeypatch.setattr(
                ctx.admission, "check", lambda d, b: checked.append(d.deployment_id) or real(d, b)
            )
            client.post("/v1/embeddings", json={"model": "embed", "input": "x"})
            assert checked == ["d-1"]
            assert [e.deployment_id for e in engine_targets.engines(ctx)] == ["d-1"]
