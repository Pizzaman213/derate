"""A GGUF on vLLM, through vllm-gguf-plugin.

vLLM removed its own GGUF loader (vllm-project/vllm#39583); the plugin
registers `gguf` once vLLM's general plugins load. Measured 2026-12-09 on a
DGX Spark with docker/vllm-gguf.Dockerfile built on the f8d35134 nightly:
`unsloth/Qwen3-0.6B-GGUF` Q8_0 went READY through derate and answered on
/v1, and a two-part split of the same file, named by part 1, loaded whole.
Without `--tokenizer <base repo>` vLLM refused the file outright, which is
why the shape carries the base model and the launch downloads its config.
"""

from __future__ import annotations

import dataclasses

import pytest

from backend.contracts import ModelShape
from backend.models.Drate_infrince.command import render
from backend.models.Drate_infrince.engines.vllm.command import RENDERED_FLAGS
from backend.models.Drate_infrince.engines.vllm.gguf import TEXT_ONLY, TOKENIZER
from backend.models.Drate_infrince.engines.vllm.gguf import gguf_refusal
from backend.models.resolver import MetadataUnavailable, ModelNotFound, ModelResolver, ShapeCache, support
from backend.models.resolver.resolver import BASE_MODEL_UNREAD
from backend.models.resolver.hf import base_model
from backend.models.resolver.imageprobe import ImageProbe, parse
from tests import fixtures as fx
from tests.unit.fakes import GGUF_CONTAINER_PATH, GGUF_MODEL_ID, launch_ctx
from tests.unit.resolver_fixtures import FilesRangeClient, write_gguf

BASE = "Qwen/Qwen2.5-0.5B-Instruct"
SHAPE = dataclasses.replace(fx.LLAMA_3_3_70B, model_id=GGUF_MODEL_ID, dtype="q4_k_m", base_model=BASE)


def _probe(gguf: bool) -> ImageProbe:
    return ImageProbe(
        runtime="vllm", image="derate-local/vllm-gguf:test", image_id="sha256:aaa",
        version="0.35.0", architectures=frozenset({"LlamaForCausalLM"}), gguf=gguf,
    )


@pytest.fixture
def probed():
    support.clear_probes()
    yield lambda found: support.record_probe(found)
    support.clear_probes()


# ---------------------------------------------------------------- base model


@pytest.mark.parametrize("tags, expected", [
    (("base_model:Qwen/Qwen3-0.6B", "base_model:quantized:Qwen/Qwen3-0.6B", "gguf"), "Qwen/Qwen3-0.6B"),
    # quantized: wins over a card that also names what IT was fine-tuned from
    (("base_model:quantized:a/chat", "base_model:a/base"), "a/chat"),
    (("base_model:a/one", "base_model:b/two"), None),  # a merge: no single config
    # an adapter's or a fine-tune's base is not what the GGUF was quantized from
    (("base_model:adapter:a/base", "base_model:a/base"), None),
    (("base_model:finetune:a/base", "base_model:a/base"), None),
    (("base_model:quantized:--trust-remote-code/x",), None),  # reaches argv: never a flag
    (("base_model:quantized:a/b c",), None),
    (("base_model:quantized:a/../etc",), None),
    (("license:apache-2.0",), None),
    ((), None),
])
def test_the_base_model_is_the_hubs_single_quantized_from_tag(tags, expected):
    assert base_model(tags) == expected


def _hub_gguf(tmp_path, tags=(), extra=()):
    path = tmp_path / "m.gguf"
    write_gguf(path, {
        "general.architecture": "llama", "general.file_type": 15, "llama.block_count": 1,
        "llama.embedding_length": 64, "llama.attention.head_count": 4,
        "llama.attention.head_count_kv": 4, "llama.vocab_size": 32,
    }, [("token_embd.weight", (64, 32), 1)])
    client = FilesRangeClient({"m.gguf": path.read_bytes()}, tags=tags, extra=extra)
    return ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "c")), client


def test_a_hub_gguf_carries_its_base_model(tmp_path):
    resolver, client = _hub_gguf(tmp_path, tags=("base_model:quantized:meta-llama/Llama-3.2-1B",))
    res = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf")
    assert res.shape.base_model == "meta-llama/Llama-3.2-1B" and client.info_calls == 1


def test_a_hub_gguf_resolves_by_the_id_its_shape_and_deployment_carry(tmp_path):
    """3090 bed, 2026-12-10: a serving GGUF's model page asked for
    `owner/repo/file.gguf` -- the id with the scheme gone, as the shape and the
    deployment carry it -- and got 404 "local models are read only from...".
    The rule is the launcher's, lexical: no leading sigil, three parts, .gguf."""
    resolver, _ = _hub_gguf(tmp_path)
    bare = resolver.resolve_full("someone/repo-GGUF/m.gguf")
    assert bare.shape.model_id == resolver.resolve_full("hf://someone/repo-GGUF/m.gguf").shape.model_id
    with pytest.raises(ModelNotFound):  # a path stays a path, read only under the roots
        resolver.resolve_full("./someone/repo-GGUF/m.gguf")
    # Its own row is the file's: launchable, so the page of a GGUF vLLM is
    # serving does not read "This file can't be loaded by vllm".
    own = [v for v in resolver.quant_variants("someone/repo-GGUF/m.gguf") if v.source == "self"]
    assert [(v.repo_id, v.gguf_file, v.launchable) for v in own] == [("someone/repo-GGUF", "m.gguf", True)]


def test_a_failed_tags_read_is_not_cached_so_the_next_resolve_asks_again(tmp_path):
    """Found by review: the None was cached with the blob for the whole TTL,
    and vLLM was refused with "names no single base model" long after the
    hub came back."""
    resolver, client = _hub_gguf(tmp_path, tags=("base_model:quantized:a/base",))
    answer = client.model_info
    client.model_info = lambda *_a, **_k: (_ for _ in ()).throw(MetadataUnavailable("hub 503"))
    first = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf")
    assert first.shape.base_model is None and first.weight_bytes > 0  # the resolve itself stands
    assert BASE_MODEL_UNREAD in first.warnings
    client.model_info = answer
    assert resolver.resolve_full("hf://someone/repo-GGUF/m.gguf").shape.base_model == "a/base"


# ---------------------------------------------------------------- projector
#
# Measured on the AGX, 2026-12-10, on a clean cache: vllm-gguf-plugin refused
# unsloth's Qwen3.8-27B UD-Q4_K_M with "Could not find mm_proj for multimodal
# Qwen3.5/3.6 GGUF" -- the base config declares vision, and the container is
# offline. The Spark had passed only because a projector was already cached.

UNSLOTH = ("mmproj-F32.gguf", "mmproj-F16.gguf", "mmproj-BF16.gguf", "Qwen3.8-27B-UD-Q4_K_M.gguf", "README.md")


@pytest.mark.parametrize("gguf_file, siblings, expected", [
    ("Qwen3.8-27B-UD-Q4_K_M.gguf", UNSLOTH, "mmproj-BF16.gguf"),  # the plugin's own order
    ("m.gguf", ("m.gguf", "mmproj-F32.gguf", "mmproj-F16.gguf"), "mmproj-F16.gguf"),
    ("m.gguf", ("m.gguf", "x-mmproj-q8.gguf", "mmproj-f32.gguf"), "mmproj-f32.gguf"),  # F32 is case-blind
    ("m.gguf", ("m.gguf", "config.json"), None),  # a text model has none
    # the plugin looks only beside the backbone: one elsewhere is never fetched
    ("Q4/m-00001-of-00002.gguf", ("Q4/m-00001-of-00002.gguf", "mmproj-BF16.gguf"), None),
    ("Q4/m.gguf", ("Q4/m.gguf", "Q4/mmproj-F16.gguf", "mmproj-BF16.gguf"), "Q4/mmproj-F16.gguf"),
    ("m.gguf", ("m.gguf", "MMPROJ-BF16.gguf"), None),  # the plugin's pattern is case-sensitive
])
def test_the_projector_is_the_one_the_plugin_would_pick(gguf_file, siblings, expected):
    from backend.models.resolver.gguf_names import projector_beside

    assert projector_beside(gguf_file, siblings) == expected


def test_a_hub_gguf_carries_its_projector_from_the_same_hub_read(tmp_path):
    resolver, client = _hub_gguf(tmp_path, tags=("base_model:quantized:a/base",), extra=("mmproj-BF16.gguf",))
    shape = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf").shape
    assert shape.gguf_projector == "mmproj-BF16.gguf" and client.info_calls == 1


def test_only_a_gguf_on_vllm_downloads_its_projector():
    from backend.models.Drate_infrince.engines.vllm.gguf import with_projector

    weights = ("someone/repo-GGUF", None, ["m.gguf", "*.json"])
    shape = dataclasses.replace(SHAPE, gguf_projector="mmproj-BF16.gguf")
    assert with_projector("vllm", shape, weights) == ("someone/repo-GGUF", None, ["m.gguf", "*.json", "mmproj-BF16.gguf"])
    assert with_projector("llamacpp", shape, weights) == weights  # renders no --mmproj; would be dead weight
    assert with_projector("vllm", SHAPE, weights) == weights  # none in the repository
    assert with_projector("vllm", shape, None) is None


def test_a_repository_that_names_itself_has_no_base(tmp_path):
    resolver, _ = _hub_gguf(tmp_path, tags=("base_model:quantized:Someone/Repo-GGUF",))
    assert resolver.resolve_full("hf://someone/repo-GGUF/m.gguf").shape.base_model is None


def test_a_resolved_hub_gguf_has_an_architecture_on_record(tmp_path):
    """It is cached under its hf:// spelling and its shape carries the id with
    the scheme gone; looking up only the second read every hub GGUF as "no
    architecture on record" and refused it on every runtime."""
    resolver, _ = _hub_gguf(tmp_path)
    shape = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf").shape
    ok, reason = resolver.supported_by(shape, "llamacpp")
    assert "no architecture on record" not in reason and ok, reason


# ---------------------------------------------------------------- the image


@pytest.mark.parametrize("gguf_name, cls", [
    ("qwen35", "Qwen3_5ForConditionalGeneration"),  # Qwen3.5 / Qwen3.8, unsloth's GGUFs
    ("qwen35moe", "Qwen3_5MoeForConditionalGeneration"),
])
def test_qwen35_ggufs_map_to_the_class_their_checkpoints_declare(gguf_name, cls, probed):
    from backend.models.resolver.support import GGUF_ARCHITECTURE_NAMES

    assert GGUF_ARCHITECTURE_NAMES[gguf_name] == cls
    probed(dataclasses.replace(_probe(gguf=True), architectures=frozenset({cls})))
    verdict = support.evaluate_runtime("vllm", (gguf_name,), "q4_k_m")
    assert verdict.ok, verdict.reason


def test_the_probe_reads_gguf_and_an_entry_without_it_is_a_miss():
    line = 'derate-imageprobe:{"version": "0.35.0", "architectures": ["LlamaForCausalLM"], "gguf": true}'
    found = parse("vllm", "img", "sha256:aaa", line)
    assert found.gguf is True
    old = found.as_dict()
    del old["gguf"]  # written before the field: re-probe, never "no GGUF"
    with pytest.raises(KeyError):
        ImageProbe.from_dict(old)


def test_an_image_without_the_plugin_refuses_gguf_and_names_it(probed):
    probed(_probe(gguf=False))
    verdict = support.evaluate_runtime("vllm", ("llama",), "q4_k_m")
    assert not verdict.ok and "vllm-gguf-plugin" in verdict.reason, verdict.reason


def test_an_image_with_the_plugin_serves_gguf(probed):
    probed(_probe(gguf=True))
    verdict = support.evaluate_runtime("vllm", ("llama",), "q4_k_m")
    assert verdict.ok, verdict.reason


def test_an_unprobed_image_stays_unverified_for_gguf(probed):
    verdict = support.evaluate_runtime("vllm", ("llama",), "q4_k_m")
    assert not verdict.ok
    # A launch in the seconds before the start-up probe lands is told what is
    # happening and what to do (3090 bed, 2026-12-10), not "path is experimental".
    assert "has not read its vLLM image yet" in verdict.reason and "Try again" in verdict.reason


# ---------------------------------------------------------------- the launch


@pytest.mark.parametrize("shape, world, expect", [
    (SHAPE, 1, None),
    (SHAPE, 2, "one rank only"),
    (dataclasses.replace(SHAPE, base_model=None), 1, "names no single base model"),
    (dataclasses.replace(SHAPE, model_id="/models/m.gguf"), 1, "file on this machine"),
])
def test_what_vllm_refuses_of_a_gguf(shape, world, expect):
    said = gguf_refusal("vllm", shape, world)
    assert said is None if expect is None else expect in said


def test_only_a_gguf_on_vllm_is_asked():
    assert gguf_refusal("llamacpp", dataclasses.replace(SHAPE, base_model=None), 4) is None
    assert gguf_refusal("vllm", fx.LLAMA_3_3_70B, 4) is None


def test_vllm_serves_the_gguf_by_its_path_with_the_base_as_tokenizer():
    argv = render(launch_ctx(shape=SHAPE, model_path_in_container=GGUF_CONTAINER_PATH), 0).argv
    assert argv[argv.index("serve") + 1] == GGUF_CONTAINER_PATH
    assert argv[argv.index(TOKENIZER) + 1] == BASE and TOKENIZER in RENDERED_FLAGS
    # the GGUF has no vision tower, so vLLM must not build the base's
    assert TEXT_ONLY in argv and TEXT_ONLY in RENDERED_FLAGS


def test_a_preview_shows_the_hub_spelling_and_a_base_less_gguf_does_not_render():
    argv = render(launch_ctx(shape=SHAPE), 0).argv
    assert argv[argv.index("serve") + 1] == GGUF_MODEL_ID and argv[argv.index(TOKENIZER) + 1] == BASE
    with pytest.raises(ValueError, match="names no single base model"):
        render(launch_ctx(shape=dataclasses.replace(SHAPE, base_model=None)), 0)


def test_an_ordinary_model_renders_as_it_did():
    argv = render(launch_ctx(), 0).argv
    assert TOKENIZER not in argv and TEXT_ONLY not in argv


def test_the_shape_round_trips_its_base_model():
    restored = ModelShape(**dataclasses.asdict(SHAPE))
    assert restored.base_model == BASE
    assert ModelShape(**{k: v for k, v in dataclasses.asdict(SHAPE).items() if k != "base_model"}).base_model is None


# ---------------------------------------------------------------- the screen


@pytest.mark.parametrize("gguf, expected", [
    (True, ["llamacpp", "vllm"]),
    (False, ["llamacpp"]),
    (None, ["llamacpp"]),  # an unprobed image is not offered
])
def test_the_runtimes_that_load_a_gguf_file_are_the_probes_answer(gguf, expected, probed):
    if gguf is not None:
        probed(_probe(gguf=gguf))
    assert support.gguf_runtimes() == expected


def test_the_variants_ladder_carries_them_for_the_models_screen(probed):
    """`ollamaTarget.partitionForRuntime` reads this to offer GGUF rows under
    vllm; without it the screen files every one as reference and blocks Serve,
    which is how a GGUF that planned and launched could not be started from
    the Models screen."""
    from fastapi.testclient import TestClient

    from backend.models.resolver import StubResolver
    from backend.serving.gateway import create_app
    from tests.unit.test_gateway import build_deps

    probed(_probe(gguf=True))
    deps = build_deps()
    resolver = StubResolver()
    resolver.quant_variants = lambda model_id: []
    deps.resolver = resolver
    with TestClient(create_app(deps)) as client:
        body = client.get("/api/models/variants?model_id=acme/Plugged").json()
    assert body["gguf_runtimes"] == ["llamacpp", "vllm"], body

