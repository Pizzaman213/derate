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
from backend.models.resolver import types
from backend.models.resolver.imageprobe import ImageProbe, parse
from backend.models.resolver.support import GGUF_ARCHITECTURE_NAMES
from tests import fixtures as fx
from tests.unit.fakes import GGUF_CONTAINER_PATH, GGUF_MODEL_ID, launch_ctx
from tests.unit.resolver_fixtures import FilesRangeClient, write_gguf

BASE = "Qwen/Qwen2.5-0.5B-Instruct"
SHAPE = dataclasses.replace(fx.LLAMA_3_3_70B, model_id=GGUF_MODEL_ID, dtype="q4_k_m", base_model=BASE)


def _probe(gguf: bool) -> ImageProbe:
    return ImageProbe(
        runtime="vllm", image="derate-local/vllm-gguf:test", image_id="sha256:aaa",
        version="0.35.0", architectures=frozenset({"LlamaForCausalLM"}), gguf=gguf,
        gguf_model_types=_EVERY_TYPE if gguf else {},
    )


#: With the plugin, the probe maps every model type whose ggml name derate
#: knows (the real image proves 28); a test narrows it with dataclasses.replace.
_EVERY_TYPE = {g: g for g in GGUF_ARCHITECTURE_NAMES}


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


def _hub_gguf(tmp_path, tags=(), extra=(), configs=None):
    path = tmp_path / "m.gguf"
    write_gguf(path, {
        "general.architecture": "llama", "general.file_type": 15, "llama.block_count": 1,
        "llama.embedding_length": 64, "llama.attention.head_count": 4,
        "llama.attention.head_count_kv": 4, "llama.vocab_size": 32,
    }, [("token_embd.weight", (64, 32), 1)])
    client = FilesRangeClient({"m.gguf": path.read_bytes()}, tags=tags, extra=extra, configs=configs)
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


def test_the_base_type_survives_the_cache_and_an_outage_is_not_cached(tmp_path, probed):
    """Repo-steward review, 2026-12-10: `config_model_type` was not written to
    the cache, so a second visit judged a Mistral ladder's GGUFs by `llama`
    alone; and a hub outage on the base's config was cached as "unreadable"
    for the whole TTL, as the tags read once was."""
    configs = {"someone/Mistral-7B": {"model_type": "mistral"}}
    resolver, client = _hub_gguf(tmp_path, tags=("base_model:quantized:someone/Mistral-7B",),
                                 configs=configs)
    config = client.config
    client.config = lambda *_a, **_k: (_ for _ in ()).throw(MetadataUnavailable("hub 503"))
    first = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf")
    assert first.shape.base_model_type == "" and BASE_MODEL_UNREAD in first.warnings
    client.config = config
    again = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf")
    assert again.shape.base_model_type == "mistral"
    client.config = lambda *_a, **_k: pytest.fail("a cached answer must not ask the hub")
    assert resolver.resolve_full("hf://someone/repo-GGUF/m.gguf").shape.base_model_type == "mistral"
    # The Resolution's own root type rides the cache too.
    from backend.models.resolver.cache import from_dict, to_dict
    assert from_dict(to_dict(dataclasses.replace(again, config_model_type="gemma3"))).config_model_type == "gemma3"
    # And a GGUF with no base is not offered on vLLM: its launch is refused.
    probed(_probe(gguf=True))
    assert support.gguf_readers("llama", None) == ["llamacpp"]
    assert support.vllm_gguf_refusal("llama", None) == support.NO_BASE_MODEL


def test_breaker_round_two(tmp_path, probed):
    """Breaker, 2026-12-10: a BF16 GGUF skipped the plugin's check (its dtype
    is `bf16`); a Qwen3.5 GGUF with no projector beside it was approved; and
    every row was judged by the asked model's base, not its own repository's."""
    probed(dataclasses.replace(_probe(gguf=True), gguf_model_types={"llama": "llama", "qwen3_5": "qwen35"}))
    bf16 = support.evaluate_runtime("vllm", ("qwen3moe",), "bf16", "qwen3_moe")
    assert not bf16.ok and "cannot map a 'qwen3_moe'" in bf16.reason
    # The projector rule: the row and the launch ask the same helper.
    why = support.vllm_gguf_refusal("qwen35", "qwen3_5", None)
    assert why == support.gguf_projector_refusal("qwen3_5", None) and "mmproj" in why
    assert support.vllm_gguf_refusal("qwen35", "qwen3_5", "mmproj-F16.gguf") is None
    shape = dataclasses.replace(SHAPE, base_model_type="qwen3_5", gguf_projector=None)
    assert "mmproj" in gguf_refusal("vllm", shape, 1)
    # Each row carries its own repository's base and projector.
    from types import SimpleNamespace

    files = ("m-Q4_K_M.gguf", "m-Q8_0.gguf", "mmproj-F16.gguf")
    info = SimpleNamespace(
        tags=("base_model:quantized:someone/Base",), siblings=files, gguf={"architecture": "qwen35"},
        file_sizes={f: 1 << 30 for f in files}, gguf_files=lambda: files)
    client = SimpleNamespace(model_info=lambda *_a, **_k: info)
    rows = ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "c"))._gguf_file_variants(
        "someone/repo-GGUF")
    assert {v.gguf_file for v in rows} == {"m-Q4_K_M.gguf", "m-Q8_0.gguf"}
    assert all(v.gguf_base == "someone/Base" and v.gguf_projector == "mmproj-F16.gguf" for v in rows)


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
    line = ('derate-imageprobe:{"version": "0.35.0", "architectures": ["LlamaForCausalLM"], '
            '"gguf": true, "gguf_model_types": {"llama": "llama", "qwen3": "qwen3"}}')
    found = parse("vllm", "img", "sha256:aaa", line)
    assert found.gguf is True and found.gguf_model_types == {"llama": "llama", "qwen3": "qwen3"}
    for field in ("gguf", "gguf_model_types"):
        old = found.as_dict()
        del old[field]  # written before the field: re-probe, never "no GGUF"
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


# ------------------------------------------------- which GGUFs vllm reads


def test_vllm_reads_a_gguf_only_where_the_plugins_own_map_completes(probed):
    """Models screen, 2026-12-10: Nemotron-3-Super GGUFs (`nemotron_h_moe`)
    read as runnable on vLLM. The plugin decides by the BASE model's
    model_type and its own name map, which the probe now runs per type: on
    the real image it fails for nemotron_h, qwen3_moe and mistral, and a
    Mistral GGUF is `llama` in its header (breaker, same day)."""
    types = {"llama": "llama", "qwen3": "qwen3", "deepseek_v3": "deepseek2"}
    probed(dataclasses.replace(_probe(gguf=True), gguf_model_types=types))

    # The base's type is what the plugin maps.
    assert support.evaluate_runtime("vllm", ("qwen3",), "q4_k_m", "qwen3").ok
    assert support.evaluate_runtime("vllm", ("deepseek2",), "q4_k_m", "deepseek_v3").ok
    mistral = support.evaluate_runtime("vllm", ("llama",), "q4_k_m", "mistral")
    assert not mistral.ok and "cannot map a 'mistral' model's GGUF" in mistral.reason
    moe = support.evaluate_runtime("vllm", ("qwen3moe",), "q4_k_m", "qwen3_moe")
    assert not moe.ok and "safetensors build on vLLM" in moe.reason
    # A file that is not the name the plugin maps that type to.
    odd = support.evaluate_runtime("vllm", ("qwen2",), "q4_k_m", "qwen3")
    assert not odd.ok and "maps a 'qwen3' model's GGUF as 'qwen3'" in odd.reason
    # No base on record: only the file's name can be checked.
    nemo = support.evaluate_runtime("vllm", ("nemotron_h_moe",), "q4_k_m")
    assert not nemo.ok and "maps no 'nemotron_h_moe' GGUF" in nemo.reason
    assert "llamacpp" not in nemo.reason  # llama.cpp's table does not list it either
    # A base whose config could not be read.
    assert "could not read one" in support.evaluate_runtime("vllm", ("llama",), "q4_k_m", "").reason

    # The screen's rows answer from the same helper, in the same words.
    assert support.gguf_readers("qwen3", "qwen3") == ["llamacpp", "vllm"]
    assert support.gguf_readers("nemotron_h_moe", "nemotron_h") == []
    assert support.gguf_readers("llama", "mistral") == ["llamacpp"]
    assert support.gguf_readers(None, None) == ["llamacpp"]  # nothing known: no claim
    assert support.vllm_gguf_refusal("llama", "mistral") == mistral.reason
    assert support.vllm_gguf_refusal("qwen3", "qwen3") is None
    assert support.gguf_runtimes() == ["llamacpp", "vllm"]  # the format, for /api/runtimes

    # A plugin map the probe could not read offers nothing on vLLM, never everything.
    probed(dataclasses.replace(_probe(gguf=True), gguf_model_types=None))
    assert support.gguf_readers("qwen3", "qwen3") == ["llamacpp"]
    assert "does not guess" in support.evaluate_runtime("vllm", ("qwen3",), "q4_k_m", "qwen3").reason
    unread = parse("vllm", "img", "sha256:a", 'derate-imageprobe:{"architectures": ["A"], "gguf": true, "gguf_model_types": null}')
    assert unread.gguf_model_types is None
    assert ImageProbe.from_dict(unread.as_dict()).gguf_model_types is None


def test_the_base_type_has_one_home_and_every_verdict_reads_it(tmp_path, probed):
    """Review, 2026-12-10: the ladder read the text stack's type (gemma3_text)
    where the GGUF path reads the root config's (gemma3), and supported_by /
    support_verdict -- the engine picker's check -- never got the base type,
    so they approved the Mistral GGUF resolve_full refused."""
    resolver, _ = _hub_gguf(tmp_path, tags=("base_model:quantized:someone/Mistral-7B",),
                            configs={"someone/Mistral-7B": {"model_type": "mistral"}})
    probed(dataclasses.replace(_probe(gguf=True), gguf_model_types={"llama": "llama"}))
    res = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf")
    assert support.gguf_base_type(res) == "mistral"
    ok, why = resolver.supported_by(res.shape, "vllm")
    assert not ok and "cannot map a 'mistral'" in why
    assert not resolver.support_verdict(res.shape).for_runtime("vllm").ok
    # A model's own rows: the ROOT config's type, which is what the plugin reads.
    vl = types.Resolution(shape=res.shape, revision="main", param_source=res.param_source,
                          quant_source=res.quant_source, support=res.support,
                          model_type="gemma3_text", config_model_type="gemma3")
    vl.shape = dataclasses.replace(res.shape, base_model=None, base_model_type=None)
    assert support.gguf_base_type(vl) == "gemma3"
    # A GGUF naming no base, or an entry cached before the field: unknown.
    assert support.gguf_base_type(dataclasses.replace(vl, config_model_type="")) is None


def test_a_strangers_base_config_cannot_crash_or_write_the_refusal(tmp_path, probed):
    """Security review: the base is whatever repository the GGUF's tags name."""
    for config in (["not", "an", "object"], {"model_type": "x" * 5000}, {"model_type": {"a": 1}}):
        resolver, _ = _hub_gguf(tmp_path, tags=("base_model:quantized:someone/Base",),
                                configs={"someone/Base": config})
        res = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf")
        assert res.shape.base_model_type == ""
    # A probe payload of the wrong shape is no map, and not a crash.
    assert parse("vllm", "i", "sha256:a",
                 'derate-imageprobe:{"architectures": ["A"], "gguf": true, "gguf_model_types": 3}'
                 ).gguf_model_types is None


def test_a_hub_gguf_carries_its_bases_model_type(tmp_path, probed):
    """The plan's verdict turns on it, read once beside the base model."""
    resolver, _ = _hub_gguf(tmp_path, tags=("base_model:quantized:someone/Mistral-7B",),
                            configs={"someone/Mistral-7B": {"model_type": "mistral"}})
    probed(dataclasses.replace(_probe(gguf=True), gguf_model_types={"llama": "llama"}))
    res = resolver.resolve_full("hf://someone/repo-GGUF/m.gguf")
    assert res.shape.base_model_type == "mistral"
    assert "cannot map a 'mistral'" in res.support.for_runtime("vllm").reason


def test_one_repositorys_architecture_speaks_for_every_gguf_row():
    """The hub reads `general.architecture` for some repositories and not
    others (Mungert's, files in subfolders); every row is the same model."""
    from backend.models.resolver.resolver import _shared_gguf_architecture
    from backend.models.resolver.types import QuantVariant

    def row(repo, arch):
        return QuantVariant(dtype="q4_k_m", label="Q4_K_M", repo_id=repo, source="gguf_file",
                            gguf_file="m.gguf", gguf_architecture=arch)

    filled = _shared_gguf_architecture([row("a/x-GGUF", "nemotron_h_moe"), row("b/x-GGUF", None)])
    assert [v.gguf_architecture for v in filled] == ["nemotron_h_moe", "nemotron_h_moe"]
    split = [row("a/x-GGUF", "llama"), row("b/x-GGUF", "qwen3"), row("c/x-GGUF", None)]
    assert _shared_gguf_architecture(split) == split


def test_a_hybrid_ggufs_per_layer_heads_resolve_at_the_largest(tmp_path):
    """Nemotron-H lists KV heads per layer, 0 on its Mamba layers, and
    `int()` of that list crashed the plan for the file."""
    path = tmp_path / "h.gguf"
    write_gguf(path, {
        "general.architecture": "nemotron_h_moe", "general.file_type": 15,
        "nemotron_h_moe.block_count": 3, "nemotron_h_moe.embedding_length": 64,
        "nemotron_h_moe.attention.head_count": [4, 0, 4],
        "nemotron_h_moe.attention.head_count_kv": [2, 0, 2],
        "nemotron_h_moe.vocab_size": 32,
    }, [("token_embd.weight", (64, 32), 1)])
    client = FilesRangeClient({"h.gguf": path.read_bytes()})
    res = ModelResolver(client=client, cache=ShapeCache(directory=tmp_path / "c")).resolve_full(
        "hf://someone/h-GGUF/h.gguf")
    assert (res.shape.num_attention_heads, res.shape.num_kv_heads) == (4, 2)
    # The head-less middle layer is priced, not dropped: with no SSM sizes in
    # the header it gets the stand-in window, and the warning says so.
    assert res.shape.cache_layout == (("full", 2, 2, 16, 0, 0), ("stand_in", 1, 4, 16, 4096, 0))
    assert (
        "GGUF header lists layers with no attention heads and does not size an "
        "SSM state; each is charged as a 4096-token window"
    ) in res.warnings

