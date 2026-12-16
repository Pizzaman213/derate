"""The runtime image is asked what it can load, and the answer wins.

Every test here is hermetic: `docker` is a shell script in tmp_path that
prints what the real one would. The point is not to verify vLLM's registry --
that changes weekly and is the whole reason this exists -- but to pin the
three rules that make asking safe, each of which a simpler version got wrong:
never pull, key the cache by image id rather than tag, and degrade to the
static table instead of raising.
"""

from __future__ import annotations

import json
import sys
import types
import stat

import pytest

from backend.models.resolver import imageprobe, support
from backend.models.resolver.imageprobe import ImageProbe, remote_config_refusal

IMAGE = "ghcr.io/example/vllm:latest"


@pytest.fixture(autouse=True)
def _no_probes_leak():
    """A probe is module state, so a test that records one must not leak it
    into the next: `support` would answer the rest of the suite from a fake
    registry."""
    support.clear_probes()
    yield
    support.clear_probes()


def _fake_docker(tmp_path, *, image_id="sha256:aaa", architectures=("LlamaForCausalLM",),
                 version="0.28.0", inspect_rc=0, run_rc=0, removed=None, out_of_tree=None):
    """A `docker` that answers `image inspect` and `run`, and logs its calls."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "calls.log"
    payload = json.dumps({
        "version": version,
        "architectures": list(architectures),
        "removed": removed or {},
        "out_of_tree": out_of_tree or {},
    })
    script = tmp_path / "docker"
    script.write_text(
        f"""#!/bin/sh
echo "$@" >> {log}
if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then
  [ {inspect_rc} -ne 0 ] && exit {inspect_rc}
  echo "{image_id}"
  exit 0
fi
if [ "$1" = "run" ]; then
  [ {run_rc} -ne 0 ] && exit {run_rc}
  echo "INFO 00:00:00 [importing.py:74] Triton is installed but 0 drivers found"
  echo 'derate-imageprobe:{payload}'
  exit 0
fi
exit 127
"""
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return str(script), log


class TestProbe:
    def test_it_reads_the_registry_out_of_the_image(self, tmp_path):
        docker, _ = _fake_docker(
            tmp_path, architectures=("LlamaForCausalLM", "Gemma4ForConditionalGeneration")
        )
        found = imageprobe.probe("vllm", IMAGE, cache_dir=tmp_path / "c", docker=docker)
        assert found is not None
        assert "Gemma4ForConditionalGeneration" in found.architectures
        assert found.version == "0.28.0"
        assert found.image == IMAGE

    def test_the_answer_survives_the_noise_the_image_prints_first(self, tmp_path):
        """vLLM logs Triton and CUDA lines to stdout on import, so the payload
        has to be found in the middle of the output rather than assumed to be
        all of it."""
        docker, _ = _fake_docker(tmp_path)
        found = imageprobe.probe("vllm", IMAGE, cache_dir=tmp_path / "c", docker=docker)
        assert found is not None and found.architectures == frozenset({"LlamaForCausalLM"})

    def test_a_missing_image_is_never_pulled(self, tmp_path):
        """The whole reason `image inspect` runs first. `docker run` would
        fetch 24 GB inside a page load, on a coordinator that may not be the
        machine that serves models at all."""
        docker, log = _fake_docker(tmp_path, inspect_rc=1)
        assert imageprobe.probe("vllm", IMAGE, cache_dir=tmp_path / "c", docker=docker) is None
        calls = log.read_text()
        assert "image inspect" in calls
        assert "run" not in calls.replace("image inspect", "")

    def test_no_docker_at_all_is_none_not_an_exception(self, tmp_path):
        """A coordinator without docker is a real deployment, not an error."""
        assert imageprobe.probe(
            "vllm", IMAGE, cache_dir=tmp_path / "c", docker=str(tmp_path / "absent")
        ) is None

    def test_a_runtime_with_no_script_is_left_alone(self, tmp_path):
        """`tts` is derate's own server, authored rather than read out of
        somebody else's image -- the only runtime with no probe script."""
        docker, log = _fake_docker(tmp_path)
        assert imageprobe.probe("tts", IMAGE, cache_dir=tmp_path / "c", docker=docker) is None
        assert not log.exists()

    def test_sglang_is_probed_the_same_way_vllm_is(self, tmp_path):
        docker, _ = _fake_docker(
            tmp_path, architectures=("LlamaForCausalLM", "Gemma4ForConditionalGeneration")
        )
        found = imageprobe.probe("sglang", IMAGE, cache_dir=tmp_path / "c", docker=docker)
        assert found is not None
        assert "Gemma4ForConditionalGeneration" in found.architectures

    def test_sglang_is_asked_with_a_gpu_and_vllm_is_not(self, tmp_path):
        """Without one the image lists 59 of its 178 architectures, and Qwen3
        was refused on SGLang."""
        for runtime, wants in (("sglang", True), ("vllm", False)):
            (where := tmp_path / runtime).mkdir()
            docker, log = _fake_docker(where)
            imageprobe.probe(runtime, IMAGE, cache_dir=where / "c", docker=docker)
            assert ("--gpus all" in log.read_text()) is wants

    def test_a_short_list_read_without_a_gpu_is_not_kept(self, tmp_path, monkeypatch):
        new = imageprobe._cache_path(tmp_path, "sglang", "sha256:1")
        monkeypatch.setattr(imageprobe, "NEEDS_GPU", frozenset())
        assert new != imageprobe._cache_path(tmp_path, "sglang", "sha256:1")

    def test_a_container_that_fails_degrades(self, tmp_path):
        docker, _ = _fake_docker(tmp_path, run_rc=1)
        assert imageprobe.probe("vllm", IMAGE, cache_dir=tmp_path / "c", docker=docker) is None

    def test_an_empty_registry_is_not_believed(self, tmp_path):
        """An image that answers with nothing is a broken probe, not a runtime
        that loads no models -- and believing it would refuse every launch."""
        docker, _ = _fake_docker(tmp_path, architectures=())
        assert imageprobe.probe("vllm", IMAGE, cache_dir=tmp_path / "c", docker=docker) is None

    def test_it_reads_removed_and_out_of_tree_architectures(self, tmp_path):
        """These cost nothing beyond the import already paid for the servable
        set -- no per-class inspection -- and are what let a refusal name a
        plugin or a dropped version instead of a dead end."""
        docker, _ = _fake_docker(
            tmp_path,
            removed={"MllamaForConditionalGeneration": "v0.10.2"},
            out_of_tree={"BartForConditionalGeneration": "https://example.com/bart-plugin"},
        )
        found = imageprobe.probe("vllm", IMAGE, cache_dir=tmp_path / "c", docker=docker)
        assert found.removed == {"MllamaForConditionalGeneration": "v0.10.2"}
        assert found.out_of_tree == {"BartForConditionalGeneration": "https://example.com/bart-plugin"}

    def test_empty_removed_and_out_of_tree_is_a_coherent_answer(self, tmp_path):
        """Unlike an empty `architectures` list, an image that has dropped or
        moved nothing is a perfectly good probe, not a broken one."""
        docker, _ = _fake_docker(tmp_path)
        found = imageprobe.probe("vllm", IMAGE, cache_dir=tmp_path / "c", docker=docker)
        assert found is not None
        assert found.removed == {}
        assert found.out_of_tree == {}


class TestProbeCache:
    def test_the_second_ask_does_not_start_a_container(self, tmp_path):
        docker, log = _fake_docker(tmp_path)
        cache = tmp_path / "c"
        first = imageprobe.probe("vllm", IMAGE, cache_dir=cache, docker=docker)
        runs = log.read_text().count("run --rm")
        second = imageprobe.probe("vllm", IMAGE, cache_dir=cache, docker=docker)
        assert first == second
        assert log.read_text().count("run --rm") == runs == 1

    def test_a_moved_tag_re_probes(self, tmp_path):
        """`:latest` is the pinned tag and it moves. Keyed by tag, the cache
        would keep answering for last week's image -- which is precisely the
        staleness this module exists to end."""
        cache = tmp_path / "c"
        old, _ = _fake_docker(tmp_path / "a", image_id="sha256:111",
                              architectures=("LlamaForCausalLM",))
        new, _ = _fake_docker(tmp_path / "b", image_id="sha256:222",
                              architectures=("LlamaForCausalLM", "Gemma4ForConditionalGeneration"))
        before = imageprobe.probe("vllm", IMAGE, cache_dir=cache, docker=old)
        after = imageprobe.probe("vllm", IMAGE, cache_dir=cache, docker=new)
        assert "Gemma4ForConditionalGeneration" not in before.architectures
        assert "Gemma4ForConditionalGeneration" in after.architectures

    def test_an_unwritable_cache_costs_a_container_start_not_the_answer(self, tmp_path):
        docker, _ = _fake_docker(tmp_path)
        blocked = tmp_path / "blocked"
        blocked.write_text("not a directory")
        assert imageprobe.probe("vllm", IMAGE, cache_dir=blocked, docker=docker) is not None

    def test_a_cache_entry_missing_removed_and_out_of_tree_re_probes(self, tmp_path):
        """A cache written before this field existed would otherwise be served
        forever as "vLLM never dropped or moved anything" -- false for every
        build there has ever been. `from_dict` requires the keys, so a stale
        entry is a `KeyError` -> a miss in `_read_cache` -> a re-probe."""
        cache = tmp_path / "c"
        cache.mkdir()
        stale = {
            "runtime": "vllm", "image": IMAGE, "image_id": "sha256:aaa",
            "version": "0.27.0", "architectures": ["LlamaForCausalLM"],
            "speculators": [],
            # `removed` / `out_of_tree` deliberately absent.
        }
        (cache / "vllm-sha256-aaa.json").write_text(json.dumps(stale))
        docker, log = _fake_docker(
            tmp_path, image_id="sha256:aaa",
            removed={"MllamaForConditionalGeneration": "v0.10.2"},
        )
        found = imageprobe.probe("vllm", IMAGE, cache_dir=cache, docker=docker)
        assert "run --rm" in log.read_text()
        assert found.removed == {"MllamaForConditionalGeneration": "v0.10.2"}


class TestImageProbeRoundTrip:
    def test_as_dict_from_dict_round_trips_removed_and_out_of_tree(self):
        original = ImageProbe(
            runtime="vllm", image=IMAGE, image_id="sha256:aaa", version="0.28.0",
            architectures=frozenset({"LlamaForCausalLM"}),
            speculators=frozenset({"Gemma4MTPModel"}),
            removed={"MllamaForConditionalGeneration": "v0.10.2"},
            out_of_tree={"BartForConditionalGeneration": "https://example.com/bart-plugin"},
            gguf=True,
            gguf_model_types={"llama": "llama", "qwen3_moe": "qwen3moe"},
            config_types=frozenset({"llama", "nemotron_h"}),
        )
        restored = ImageProbe.from_dict(original.as_dict())
        assert restored == original


class TestRemoteConfig:
    """A config type the image knows nowhere is read only through the
    repository's own Python. Phi-4-reasoning-vision (`phi4-siglip`) planned
    as servable on the sweep bed and died in vLLM's ModelConfig asking for
    trust_remote_code."""

    def _record(self, types):
        support.clear_probes()
        support.record_probe(ImageProbe(
            runtime="vllm", image=IMAGE, image_id="sha256:aaa", version="0.28.0",
            architectures=frozenset({"Phi4ForCausalLMV"}), config_types=types,
        ))

    def test_an_unknown_config_type_needs_trust_remote_code(self):
        self._record(frozenset({"llama", "nemotron_h"}))
        why = remote_config_refusal(support.probed("vllm"), "phi4-siglip", True, False)
        assert why == (
            f"Its config type `phi4-siglip` is defined only in the repository's own "
            f"Python, which {IMAGE} (0.28.0) runs only with trust_remote_code. Turn "
            "on trust remote code to launch it; that executes the repository's code "
            "on the serving machine."
        )
        assert remote_config_refusal(support.probed("vllm"), "phi4-siglip", True, True) is None

    def test_a_type_the_image_knows_loads_without_it(self):
        """Nemotron-H ships an auto_map too, and transformers reads nemotron_h."""
        self._record(frozenset({"llama", "nemotron_h"}))
        assert remote_config_refusal(support.probed("vllm"), "nemotron_h", True, False) is None

    def test_an_unread_list_refuses_nothing(self):
        self._record(None)
        assert remote_config_refusal(support.probed("vllm"), "phi4-siglip", True, False) is None


class TestTheProbeWins:
    def _probe(self, *architectures, removed=None, out_of_tree=None):
        return ImageProbe(
            runtime="vllm", image=IMAGE, image_id="sha256:aaa",
            version="0.28.0", architectures=frozenset(architectures),
            removed=removed or {}, out_of_tree=out_of_tree or {},
        )

    def test_an_architecture_the_static_table_never_heard_of_is_supported(self):
        """The bug this whole module exists for: the image could load it, the
        list could not name it, and the launch was refused with a 400."""
        arch = "Gemma4ForConditionalGeneration"
        support.clear_probes()
        support.record_probe(self._probe("LlamaForCausalLM", arch))
        assert support.build_verdict((arch,), "bf16").for_runtime("vllm").ok

    def test_a_probed_sglang_image_also_beats_its_static_table(self):
        """The motivating case: `Gemma4ForConditionalGeneration` is missing
        from the hand-kept `SGLANG_ARCHITECTURES`, and a real SGLang image
        registers it. The probe has to win here exactly as it does for vllm."""
        arch = "Gemma4ForConditionalGeneration"
        assert arch not in support.SGLANG_ARCHITECTURES
        support.record_probe(ImageProbe(
            runtime="sglang", image=IMAGE, image_id="sha256:bbb",
            version="0.5.12", architectures=frozenset({"LlamaForCausalLM", arch}),
        ))
        assert support.build_verdict((arch,), "bf16").for_runtime("sglang").ok

    def test_an_architecture_the_image_dropped_stops_being_supported(self):
        """The other direction, and the reason this cannot be additive-only:
        vLLM removes models. `MllamaForConditionalGeneration` -- Llama 3.2
        Vision -- was on the static list after the image could no longer load
        it, which is a launch that clears every gate and dies at load."""
        support.record_probe(self._probe("LlamaForCausalLM"))
        entry = support.build_verdict(("MllamaForConditionalGeneration",), "bf16")
        assert not entry.for_runtime("vllm").ok

    def test_a_refusal_cites_the_image_it_read(self):
        """"Not in vllm's list" is unfalsifiable from the outside. Naming the
        image and its version makes the claim checkable."""
        support.record_probe(self._probe("LlamaForCausalLM"))
        reason = support.build_verdict(("NoSuchForCausalLM",), "bf16").for_runtime("vllm").reason
        assert IMAGE in reason and "0.28.0" in reason

    def test_without_a_probe_the_static_table_still_answers(self):
        """The fallback is not a degraded mode to apologise for -- it is what
        every machine without a docker socket runs on."""
        assert support.build_verdict(("LlamaForCausalLM",), "bf16").for_runtime("vllm").ok

    def test_runtimes_serving_follows_the_probe(self):
        """`_elsewhere` sends a refused reader to another runtime by name. If
        it read the static table while the verdict read the probe, it could
        name a runtime that no longer loads the thing."""
        support.record_probe(self._probe("OnlyHereForCausalLM"))
        assert support.runtimes_serving(("OnlyHereForCausalLM",)) == ["vllm"]
        assert "vllm" not in support.runtimes_serving(("LlamaForCausalLM",))

    def test_a_registered_but_known_broken_architecture_is_not_offered_elsewhere(self):
        """Registration alone is not "loads it" -- `DiffusionGemmaForBlockDiffusion`
        is in vLLM's own registry and still refused, via `VLLM_KNOWN_BROKEN`,
        for a documented CUDA graph capture crash. A reader refused on sglang
        or tts must not be told "the vllm runtime loads it" when vllm's own
        verdict for the same architecture is also UNSUPPORTED."""
        support.record_probe(self._probe(
            "LlamaForCausalLM", "DiffusionGemmaForBlockDiffusion",
        ))
        assert support.runtimes_serving(("DiffusionGemmaForBlockDiffusion",)) == []
        reason = support.build_verdict(
            ("DiffusionGemmaForBlockDiffusion",), "bf16"
        ).for_runtime("sglang").reason
        assert "vllm" not in reason

    def test_architectures_for_is_the_one_lookup(self):
        support.record_probe(self._probe("OnlyHereForCausalLM"))
        assert support.architectures_for("vllm") == frozenset({"OnlyHereForCausalLM"})
        # Untouched runtimes keep their own tables.
        assert "LlamaForCausalLM" in support.architectures_for("sglang")
        assert support.architectures_for("nonsense") == frozenset()

    def test_a_refusal_names_the_out_of_tree_plugin(self):
        """"Not in the registry" is true and useless when the architecture
        moved to a plugin vLLM itself names. Say where it went."""
        support.record_probe(self._probe(
            "LlamaForCausalLM",
            out_of_tree={"BartForConditionalGeneration": "https://example.com/bart-plugin"},
        ))
        reason = support.build_verdict(
            ("BartForConditionalGeneration",), "bf16"
        ).for_runtime("vllm").reason
        assert "https://example.com/bart-plugin" in reason
        assert not support.build_verdict(
            ("BartForConditionalGeneration",), "bf16"
        ).for_runtime("vllm").ok

    def test_a_refusal_names_the_version_that_dropped_it(self):
        """Distinct from "never supported": the operator's next move is an
        older image, not a different checkpoint."""
        support.record_probe(self._probe(
            "LlamaForCausalLM",
            removed={"MllamaForConditionalGeneration": "v0.10.2"},
        ))
        reason = support.build_verdict(
            ("MllamaForConditionalGeneration",), "bf16"
        ).for_runtime("vllm").reason
        assert "v0.10.2" in reason

    def test_an_architecture_absent_from_both_new_dicts_keeps_the_old_wording(self):
        support.record_probe(self._probe("LlamaForCausalLM"))
        reason = support.build_verdict(
            ("NoSuchForCausalLM",), "bf16"
        ).for_runtime("vllm").reason
        assert "is not in the model registry of" in reason


class TestResolverStart:
    def test_start_returns_before_the_probe_does(self):
        """The gateway's resolver step is bounded by `startup_step_timeout_s`
        -- five seconds, against a container start of fifteen to thirty. A
        blocking probe would be recorded as a degraded startup and its answer
        thrown away."""
        from backend.models.resolver.resolver import ModelResolver

        resolver = ModelResolver(runtime_images={"vllm": "no-such-image:ever"})
        assert resolver.start() is None
        assert support.probed("vllm") is None

    def test_no_images_means_no_thread_at_all(self):
        from backend.models.resolver.resolver import ModelResolver

        assert ModelResolver().start() is None


class TestSglangClassificationHeuristic:
    """Unlike vLLM's, sglang's classification heuristic (MRO-ancestor-name
    markers, because sglang's registry is one flat dict with no category
    sets to subtract by) lives entirely inside a string that only runs in
    the real container -- the one piece of sglang logic nothing else here
    tests hermetically. This execs the literal `_SGLANG_SCRIPT` against a
    fake `sglang` package carrying the real tricky cases this session's
    investigation of the real image turned up: `MistralModel`'s hidden
    pooling ancestry (a real false negative -- its own name says nothing
    about pooling, only `LlamaEmbeddingModel`'s does) and
    `EmbeddingAccessMixin` sitting on plainly generative classes too (a real
    false positive trap it is not).
    """

    def _run_script(self, models: dict, version: str = "0.5.12") -> dict:
        import contextlib
        import io
        import sys
        import types

        sglang_mod = types.ModuleType("sglang")
        sglang_mod.__version__ = version
        srt_mod = types.ModuleType("sglang.srt")
        models_pkg = types.ModuleType("sglang.srt.models")
        registry_mod = types.ModuleType("sglang.srt.models.registry")

        class _FakeModelRegistry:
            pass

        fake_registry = _FakeModelRegistry()
        fake_registry.models = models
        registry_mod.ModelRegistry = fake_registry
        # Mirrors what Python's own import machinery sets up for a real
        # package, so `from sglang.srt.models.registry import ModelRegistry`
        # has no way to tell this isn't one.
        sglang_mod.srt = srt_mod
        srt_mod.models = models_pkg
        models_pkg.registry = registry_mod

        names = (
            "sglang", "sglang.srt", "sglang.srt.models", "sglang.srt.models.registry",
        )
        saved = {name: sys.modules.get(name) for name in names}
        sys.modules.update({
            "sglang": sglang_mod, "sglang.srt": srt_mod,
            "sglang.srt.models": models_pkg, "sglang.srt.models.registry": registry_mod,
        })
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                exec(compile(imageprobe._SGLANG_SCRIPT, "<sglang_script>", "exec"), {})
            out = buf.getvalue()
        finally:
            for name, mod in saved.items():
                if mod is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = mod

        line = next(l for l in out.splitlines() if l.startswith("derate-imageprobe:"))
        return json.loads(line[len("derate-imageprobe:"):])

    def test_classifies_every_tricky_case_correctly(self):
        class LlamaEmbeddingModel:
            pass

        class MistralModel(LlamaEmbeddingModel):
            """The real false negative this session's investigation found:
            its own name says nothing about pooling."""

        class FooForCausalLM:
            pass

        class BarForCausalLMEagle3:
            pass

        class TransformersForCausalLM:
            pass

        class EmbeddingAccessMixin:
            pass

        class Gemma3ForCausalLM(EmbeddingAccessMixin):
            """The real false-positive trap: carries the mixin and is
            plainly generative -- must not be excluded by it."""

        payload = self._run_script({
            "FooForCausalLM": FooForCausalLM,
            "LlamaEmbeddingModel": LlamaEmbeddingModel,
            "MistralModel": MistralModel,
            "BarForCausalLMEagle3": BarForCausalLMEagle3,
            "TransformersForCausalLM": TransformersForCausalLM,
            "Gemma3ForCausalLM": Gemma3ForCausalLM,
        })

        servable = set(payload["architectures"])
        assert servable == {"FooForCausalLM", "Gemma3ForCausalLM"}

    def test_a_non_class_registry_entry_is_skipped_not_crashed_on(self):
        """`ModelRegistry.models`'s real type hint allows a lazy string
        reference as a value, not only a class -- `isinstance(cls, type)`
        in the script is what that guards against."""
        class FooForCausalLM:
            pass

        payload = self._run_script({
            "FooForCausalLM": FooForCausalLM,
            "SomeLazyRef": "sglang.srt.models.lazy:SomeLazyRef",
        })
        assert payload["architectures"] == ["FooForCausalLM"]

    def test_the_scripts_own_version_string_reaches_the_payload(self):
        class FooForCausalLM:
            pass

        payload = self._run_script({"FooForCausalLM": FooForCausalLM}, version="0.6.0")
        assert payload["version"] == "0.6.0"


class TestVllmGgufModelTypes:
    """`gguf_model_types()` decides which GGUFs vLLM is offered, and it runs
    only inside the image. This execs the literal function from
    `_VLLM_SCRIPT` against fake gguf / transformers / plugin / registry
    modules (repo-steward review, 2026-12-10: nothing ran it outside the
    image, and the support tests fed hand-written maps)."""

    def _run(self, *, plugin=True, quant=("gguf",)):
        script = imageprobe._VLLM_SCRIPT
        body = script[script.index("def gguf_model_types():"):script.index('print("derate-imageprobe:"')]

        class Config:
            def __init__(self, mt):
                self.model_type, self.num_hidden_layers = mt, 32

            def get_text_config(self):
                return self

        class Adapter:
            def __init__(self, cfg):
                self.cfg = cfg

            def build_name_map(self, files, model_config):
                # At full depth: cut short, DeepSeek-V3's dense layers hid its experts.
                assert self.cfg.num_hidden_layers == 32
                if self.cfg.model_type == "qwen3_moe_broken":
                    raise RuntimeError("Failed to map GGUF parameters (2)")
                return {"model.embed_tokens.weight": "token_embd.weight"}

        class ClaimsGemma4:
            @staticmethod
            def matches(cfg):
                return cfg.model_type == "gemma4"

        mods = {
            "gguf": types.SimpleNamespace(MODEL_ARCH_NAMES={
                1: "llama", 2: "qwen3moe", 3: "mpt", 4: "gemma4", 5: "qwen3_moe_broken"}),
            "transformers": types.SimpleNamespace(
                AutoConfig=types.SimpleNamespace(for_model=Config)),
            "transformers.models.auto.configuration_auto": types.SimpleNamespace(
                CONFIG_MAPPING_NAMES={"llama": 1, "qwen3_moe": 1, "mpt": 1, "gemma4": 1,
                                      "qwen3_moe_broken": 1, "bert": 1}),
            "transformers.models.auto.modeling_auto": types.SimpleNamespace(
                MODEL_FOR_CAUSAL_LM_MAPPING_NAMES={
                    "llama": "LlamaForCausalLM", "qwen3_moe": "Qwen3MoeForCausalLM",
                    "mpt": "MptForCausalLM", "qwen3_moe_broken": "Qwen3MoeForCausalLM"}),
            "vllm.model_executor.models": types.SimpleNamespace(
                ModelRegistry=types.SimpleNamespace(get_supported_archs=lambda: [
                    "LlamaForCausalLM", "Qwen3MoeForCausalLM", "MPTForCausalLM"])),
        }
        if plugin:
            mods["vllm_gguf_plugin"] = types.ModuleType("vllm_gguf_plugin")
            mods["vllm_gguf_plugin.weights_adapter"] = types.SimpleNamespace(
                _ADAPTER_REGISTRY=[ClaimsGemma4], get_weights_adapter=Adapter)
        saved = {k: sys.modules.get(k) for k in [*mods, "vllm_gguf_plugin", "vllm_gguf_plugin.weights_adapter"]}
        for k in saved:
            sys.modules.pop(k, None)
        sys.modules.update(mods)
        # The script silences logging and warnings for its whole process (the
        # image's); here that process is pytest's, so both are put back.
        import logging
        import warnings

        disabled = logging.root.manager.disable
        try:
            with warnings.catch_warnings():
                scope = {"QUANTIZATION_METHODS": list(quant)}
                exec(body, scope)
                return scope["gguf_model_types"]()
        finally:
            logging.disable(disabled)
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_only_types_whose_own_map_completes_and_whose_class_vllm_has(self):
        # llama maps; qwen3_moe is renamed to its ggml name; gemma4 is
        # claimed by an adapter with no causal-LM class; mpt's class is not in
        # vLLM's registry (vLLM spells it MPTForCausalLM); the broken type's
        # map raises; bert has no causal class and no adapter.
        assert self._run() == {"llama": "llama", "qwen3_moe": "qwen3moe", "gemma4": "gemma4"}

    def test_no_gguf_method_maps_nothing_and_no_plugin_is_unread(self):
        assert self._run(quant=("fp8",)) == {}
        assert self._run(plugin=False) is None
