"""What a model is for, and the evidence it takes to say so.

The Models screen filters and labels by this, so a kind with nothing behind it
is a false claim on every row it reaches. Each case here is either one piece
of evidence naming a kind, or a place where there is none and the answer has
to be "unknown".
"""

from __future__ import annotations

import json
import os
import struct
import threading

import pytest
from fastapi.testclient import TestClient

from backend.contracts import Modality
from backend.cluster.inventory import ModelInventory
from backend.cluster.inventory.api import record_payload
from backend.cluster.registry import modelcache
from backend.models.resolver import ModelResolver, gguf
from backend.models.resolver.cache import ShapeCache
from backend.models.resolver.kind import kind_for, kind_for_tag, kind_from_evidence
from backend.serving.gateway import create_app, engine_targets
from backend.serving.gateway.internal_api import _modality_of

from .resolver_fixtures import FilesRangeClient, WeightIndexHarness, load_config, write_gguf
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
    "weights": False,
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


@pytest.mark.parametrize("evidence", [
    {"architectures": [{}]}, {"architectures": 5}, {"pipeline_tag": ["x"]}, {"architectures": "LlamaForCausalLM"},
])
def test_a_node_that_sends_nonsense_names_no_kind(evidence):
    """One bad node raised here, and no node's disk facts were stored."""
    assert kind_from_evidence(evidence) is None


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
        (snap / name).parent.mkdir(exist_ok=True)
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


def half_read(path, metadata):
    """A GGUF whose tokenizer runs off the end of the file."""
    write_gguf(path, {**metadata, "tokenizer.ggml.tokens": ["a"] * 5000}, [])
    path.write_bytes(path.read_bytes()[:-100])


def test_a_gguf_says_what_it_is_in_its_own_header(tmp_path):
    chat = snapshot(tmp_path / "c", "models--a--c", {})
    half_read(chat / "m-Q4.gguf", {"general.architecture": "qwen3"})
    embed = snapshot(tmp_path / "e", "models--a--e", {})
    half_read(embed / "m-Q4.gguf", {"general.architecture": "qwen3", "qwen3.pooling_type": 3})
    assert kind_from_evidence(evidence(tmp_path / "c")) == "text"
    assert kind_from_evidence(evidence(tmp_path / "e")) == "embedding"


def test_a_tag_in_the_body_of_the_card_is_prose_not_metadata(tmp_path):
    snapshot(tmp_path, "models--a--b", {"README.md": "# x\npipeline_tag: text-to-speech\n"})
    assert evidence(tmp_path)["pipeline_tag"] is None


@pytest.mark.parametrize("body", ["{not json", "[]", '{"architectures": "x"}', "\x00"])
def test_files_a_stranger_wrote_never_break_the_scan(tmp_path, body):
    snapshot(tmp_path, "models--a--b", {"config.json": body, "README.md": body})
    assert evidence(tmp_path)["architectures"] == []


def nested_arrays(depth):
    """A GGUF whose first value is an array in an array in an array..."""
    return (
        b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + struct.pack("<Q", 1) + b"a"
        + struct.pack("<I", 9) + struct.pack("<IQ", 9, 1) * depth
    )


def test_a_header_nested_past_the_stack_hides_only_itself(tmp_path):
    """It used to raise RecursionError out of the scan, and one 36 KB download
    then read as a node with no models at all."""
    (snapshot(tmp_path, "models--a--bad", {}) / "m-Q4.gguf").write_bytes(nested_arrays(3000))
    snapshot(tmp_path, "models--a--good", {"modules.json": "[]"})
    found = {r["repo_id"]: r["evidence"] for r in modelcache.scan(tmp_path)["repos"]}
    assert kind_from_evidence(found["a/good"]) == "embedding"
    assert kind_from_evidence(found["a/bad"]) is None


def test_a_repository_that_cannot_be_read_costs_only_its_own_evidence(tmp_path, monkeypatch):
    snapshot(tmp_path, "models--a--b", {"config.json": "{}"})
    monkeypatch.setattr(
        "backend.cluster.registry.evidence._read", lambda _repo, _revisions: 1 / 0
    )
    (found,) = modelcache.scan(tmp_path)["repos"]
    assert (found["bytes"], found["evidence"]) == (10, None)


def test_what_a_repository_says_can_always_be_sent(tmp_path):
    """JSON can spell half a character, and no response can carry one."""
    snapshot(
        tmp_path,
        "models--a--b",
        {
            "config.json": '{"architectures": ["Qwen3ForCausalLM", "\\ud800"]}',
            "README.md": "---\npipeline_tag: " + "x" * 100_000 + "\n---\n",
        },
    )
    sent = json.dumps(evidence(tmp_path), ensure_ascii=False).encode("utf-8")
    assert len(sent) < 1000
    assert kind_from_evidence(evidence(tmp_path)) is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
@pytest.mark.parametrize("name", ["config.json", "README.md", "m-Q4.gguf"])
def test_a_pipe_in_the_cache_is_not_waited_on(tmp_path, name):
    """Opening one blocks until something writes to it, and nothing will."""
    os.mkfifo(snapshot(tmp_path, "models--a--b", {}) / name)
    scan = threading.Thread(target=modelcache.scan, args=(tmp_path,), daemon=True)
    scan.start()
    scan.join(5)
    assert not scan.is_alive()


def test_a_poll_reads_the_start_of_a_header_and_no_more(tmp_path):
    """The resolver may walk 256 MiB of a header once. A scan runs for every
    repository on every poll."""
    path = snapshot(tmp_path, "models--a--b", {}) / "m-Q4.gguf"
    many = 4_000_000
    with path.open("wb") as out:
        out.write(b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + struct.pack("<Q", 1) + b"a")
        out.write(struct.pack("<IIQ", 9, 8, many))
        out.truncate(out.tell() + 8 * many)
    reads = []
    real = gguf.FileReader.read
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(gguf.FileReader, "read", lambda s, n: reads.append(n) or real(s, n))
        assert evidence(tmp_path)["architectures"] == []
    assert sum(reads) <= gguf.OPENING_BYTE_BUDGET + 8


@pytest.mark.parametrize(
    "files,whole",
    [
        (["config.json", "tokenizer.json"], False),
        (["model.safetensors"], True),
        (["model-00001-of-00002.safetensors"], False),
        (["model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors"], True),
        # Either quantization alone is a model somebody can run.
        (["Q8-00001-of-00002.gguf", "Q4.gguf"], True),
        (["mmproj-F16.gguf", "imatrix.gguf"], False),
        (["optimizer.pt", "training_args.bin"], False),
        # DeepSeek-V3 and Kimi-K2 number their parts like this.
        (["model-00001-of-000163.safetensors"], False),
        (["model-1-of-61.safetensors"], False),
        (["model-1-of-2.safetensors", "model-2-of-2.safetensors"], True),
        (["2_Dense/model.safetensors"], False),
        # Half of each format is not one whole model.
        (["m-00001-of-00002.safetensors", "m-00001-of-00002.gguf"], False),
    ],
)
def test_a_folder_is_a_download_when_its_weights_are_in_it(tmp_path, files, whole):
    """76 of the 412 folders on one real machine held no model."""
    snapshot(tmp_path, "models--a--b", dict.fromkeys(files, "x"))
    assert evidence(tmp_path)["weights"] is whole


def test_a_format_nobody_here_can_judge_is_not_called_missing(tmp_path, monkeypatch):
    """A complete 2.3 GiB .nemo model read as not downloaded."""
    from backend.cluster.registry import evidence as module

    monkeypatch.setattr(module, "_SURELY_A_MODEL", 10)
    snapshot(tmp_path, "models--a--b", {"config.json": "{}", "weights.newformat": "x" * 20})
    assert evidence(tmp_path)["weights"] is None


def test_weights_under_the_revision_before_are_still_on_the_disk(tmp_path):
    """A new commit moves ``main`` to a revision holding only what was read."""
    snapshot(tmp_path, "models--a--b", {"model.safetensors": "x"})
    repo_dir = tmp_path / "models--a--b"
    newer = repo_dir / "snapshots" / "newer"
    newer.mkdir()
    (newer / "config.json").write_text("{}")
    (repo_dir / "refs").mkdir(exist_ok=True)
    (repo_dir / "refs" / "main").write_text("newer")
    assert evidence(tmp_path)["weights"] is True


def test_a_folder_that_cannot_be_read_costs_only_itself(tmp_path):
    snapshot(tmp_path, "models--a--b", {"model.safetensors": "x"})
    os.mkdir(os.fsencode(tmp_path) + b"/models--a--\xff")
    shut = tmp_path / "models--a--shut"
    shut.mkdir()
    shut.chmod(0)
    try:
        found = modelcache.scan(tmp_path)
    finally:
        shut.chmod(0o700)
    assert "a/b" in [r["repo_id"] for r in found["repos"]]
    json.dumps(found, ensure_ascii=False).encode()


def test_a_model_in_the_shared_store_is_its_own_size(tmp_path):
    """The newer hub library links each blob into ``hub/blobs/``. Counting the
    links called a 15 GiB model 4 MiB."""
    snapshot(tmp_path, "models--a--b", {})
    (tmp_path / "blobs").mkdir()
    (tmp_path / "blobs" / "shared").write_bytes(b"x" * 5000)
    (tmp_path / "models--a--b" / "blobs" / "w").symlink_to("../../blobs/shared")
    (found,) = modelcache.scan(tmp_path)["repos"]
    assert found["model_bytes"] == 5010
    assert found["bytes"] < 1000


def test_weights_in_a_folder_count_and_a_link_to_nothing_does_not(tmp_path):
    snap = snapshot(tmp_path / "in", "models--a--b", {})
    (snap / "UD-Q4").mkdir()
    (snap / "UD-Q4" / "m.gguf").write_text("x")
    assert evidence(tmp_path / "in")["weights"] is True
    snap = snapshot(tmp_path / "gone", "models--a--b", {})
    (snap / "model.safetensors").symlink_to("../../blobs/never")
    assert evidence(tmp_path / "gone")["weights"] is False


@pytest.mark.parametrize("beside", ["Dflash-model.gguf", "imatrix.gguf", "._model-Q4.gguf"])
def test_the_weights_are_read_and_not_what_sits_beside_them(tmp_path, beside):
    snap = snapshot(tmp_path, "models--a--b", {beside: "not a model"})
    write_gguf(snap / "model-Q4.gguf", {"general.architecture": "qwen3"}, [])
    assert kind_from_evidence(evidence(tmp_path)) == "text"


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


def test_the_list_gives_the_models_size_and_not_its_folders(inv):
    folder = {**repo("org/e", size=10), "model_bytes": 5000}
    inv.refresh_cache(cache_report([node_ok("a", [folder, repo("org/old", size=7)])]))
    assert {m.model_id: m.bytes_on_disk for m in inv.list_models()} == {"org/e": 5000, "org/old": 7}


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


def test_the_files_answer_for_a_deployment_that_only_says_text(inv):
    """Text is what a launch records when nothing told it otherwise, so it is
    the weakest evidence here rather than the first word."""
    dep = FakeDeployment("d-1", "m", FakeShape("org/e"))
    dep.modality = "text"
    inv.refresh_fast(deployments=[dep])
    assert kinds(inv) == {"org/e": None}
    inv.refresh_cache(
        cache_report([node_ok("a", [{**repo("org/e"), "evidence": EMBEDDING_REPO}])])
    )
    assert kinds(inv) == {"org/e": "embedding"}


def test_text_is_not_claimed_because_a_launch_recorded_nothing_better(inv):
    """The files name a kind this build has no word for, and the launch wrote
    text because it had to write something."""
    dep = FakeDeployment("d-1", "m", FakeShape("org/e"))
    dep.modality = "text"
    inv.refresh_fast(deployments=[dep])
    depth = {**EMBEDDING_REPO, "architectures": [], "pools": False, "pipeline_tag": "depth-estimation"}
    inv.refresh_cache(cache_report([node_ok("a", [{**repo("org/e"), "evidence": depth}])]))
    assert kinds(inv) == {"org/e": None}


def test_a_deployment_that_names_a_modality_is_believed(inv):
    dep = FakeDeployment("d-1", "m", FakeShape("org/s"))
    dep.modality = "speech"
    inv.refresh_fast(deployments=[dep])
    assert kinds(inv) == {"org/s": "speech"}


def test_a_provider_model_has_no_kind_of_its_own(inv):
    """No provider here publishes one. The modality on its record is read off
    the model's name, and text when the name says nothing."""
    inv.refresh_fast(
        provider_facts=[provider_fact()],
        catalogues={"openrouter": [catalogue_row("qwen/qwen2.5-vl-72b", modality="text")]},
    )
    assert kinds(inv) == {"qwen/qwen2.5-vl-72b": None}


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


class TestHubGGUFKind:
    """One file in a Hugging Face repository, resolved and then looked up by
    the id its deployment carries, which has no ``hf://``."""

    def _resolve(self, tmp_path, *, extra=(), tag=None):
        path = tmp_path / "m-Q4_K_M.gguf"
        write_gguf(
            path,
            {
                "general.architecture": "qwen3",
                "qwen3.block_count": 1,
                "qwen3.embedding_length": 8,
                "qwen3.attention.head_count": 1,
                "qwen3.attention.head_count_kv": 1,
            },
            [("token_embd.weight", (8, 4), 1)],
        )
        client = FilesRangeClient({path.name: path.read_bytes()}, extra=extra)
        facts = client.model_info
        client.model_info = lambda *a: (lambda i: setattr(i, "pipeline_tag", tag) or i)(facts(*a))
        resolver = ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "cache"))
        resolver.resolve_full(f"hf://org/repo-GGUF/{path.name}")
        return resolver.known_kind(f"org/repo-GGUF/{path.name}")

    def test_it_is_found_under_the_id_it_runs_as(self, tmp_path):
        assert self._resolve(tmp_path) == "text"

    def test_a_projector_beside_it_is_vision_as_it_is_on_disk(self, tmp_path):
        assert self._resolve(tmp_path, extra=("mmproj-BF16.gguf",)) == "vision"

    def test_its_publisher_is_heard_as_it_is_on_disk(self, tmp_path):
        assert self._resolve(tmp_path, tag="sentence-similarity") == "embedding"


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
