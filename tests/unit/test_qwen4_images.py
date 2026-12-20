"""Which vLLM images Qwen4 launches on: every machine's default is one, a node
that lacks it pulls it, and any other build is refused by a row it can pin."""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests import fixtures as fx
from tests.unit.test_qwen4_cache import qualified_deployment, qwen_resolution


@pytest.mark.parametrize("image_id", [
    # The upstream f8d35134 nightly an x86 machine (an RTX 5090) can actually
    # hold: config digest under overlay2, index digest under containerd.
    "sha256:f465c95474dafc03b91911e938bb9feb0b2f58b1c31e9fd62b9e95ac133129ad",
    "sha256:962500dbd74500dcedbb3fa25ade51912e33fe06794fb2dc58b2432acf5ae344",
    # derate's GB10 default: config digest, then the manifest containerd names.
    "sha256:e10b42ec939ba86a21e165359a361d0e98ef3c452b58a2375373d8645ade4291",
    "sha256:011deb92ae13b2694c4126927ed14a91cccb8ca45fa9af7c0004093e69907edf",
])
def test_another_build_at_the_same_commit_qualifies(image_id):
    from backend.models.fit.qwen4_cache import require_qwen4_launch

    dep = qualified_deployment()
    require_qwen4_launch(
        dep.shape, dep.plan, dep.runtime, image_id, dep.kv_dtype, dep.engine_options,
        None, 0, (), (),
    )


@pytest.mark.parametrize("image_id", [
    # What `vllm-gguf:latest` still was on spark-26af (vLLM 0.28.1), and the
    # multi-arch index of that tag, which the x86 vLLM 0.35.0 build answers to.
    "sha256:981b5a0b7094e5c1db8484ea2d8ec45623f001fb2668c223fb89fa27a63e5d5a",
    "sha256:1aa428b632926f9084ac75a55774a49e916c142cbb3766b0568e5ba56a87f1d5",
])
def test_any_other_image_is_refused_naming_a_row_this_machine_can_pin(image_id, tmp_path):
    from backend.models.Drate_infrince import catalog
    from backend.models.fit.qwen4_cache import require_qwen4_launch

    dep = qualified_deployment()
    with pytest.raises(ValueError) as caught:
        require_qwen4_launch(
            dep.shape, dep.plan, dep.runtime, image_id, dep.kv_dtype,
            dep.engine_options, None, 0, (), (),
        )
    message = str(caught.value)
    assert f"image_id is {image_id}" in message and "DERATE_VLLM_IMAGE" in message
    arches = {r.id: r.arch for r in catalog.load("vllm", root=tmp_path)[0] if r.id in message}
    assert arches == {"vllm-gguf-gb10": "arm64", "upstream-nightly-f8d35134": "amd64"}


def test_a_spark_without_the_image_plans_qwen4_and_the_launch_pulls_it(tmp_path, monkeypatch):
    """Fresh machine, nothing pinned, nothing probed: the default's digest says
    which build the pull brings, so neither the plan nor the launch refuses."""
    from backend.models.resolver import support
    from backend.models.resolver.stub import StubResolver
    from tests.unit.test_launcher import IMAGE, _launcher
    from tests.unit.test_plan_preview import _preview_client

    resolution = replace(
        qwen_resolution(), architectures=("Qwen4MoeForConditionalGeneration",),
        remote_code=True, max_position_embeddings=8192,
    )
    launcher, agent = _launcher(fx.SPARK_01)
    agent.script["GET spark-01 /agent/images"] = (200, {IMAGE: {"present": False}})
    monkeypatch.setattr(StubResolver, "resolve_full", lambda *args, **kwargs: resolution)
    # The real reading of the engine's list, which the stub resolver skips.
    monkeypatch.setattr(StubResolver, "supported_by", lambda self, shape, runtime: support.evaluate_runtime(
        runtime, resolution.architectures, shape.dtype).as_tuple())
    support.clear_probes()
    with _preview_client(tmp_path) as client:
        adapter = client.app.state.ctx.deps.deployments.adapter
        for target in (adapter, adapter._real):
            monkeypatch.setattr(target, "image_id_for", launcher.image_id_for, raising=False)
        planned = client.post("/api/plan", json={
            "model_id": resolution.shape.model_id, "context": 4096, "concurrency": 1,
            "trust_remote_code": True})
        assert planned.status_code == 200, planned.text
        assert "supported architecture list" not in planned.text

    dep = qualified_deployment()
    kw = dict(kv_dtype="fp8", engine_options=dep.engine_options,
              kv_cache_memory_bytes=dep.fit.breakdown.kv_cache)
    argv = launcher.preview(dep.plan, dep.shape, "vllm", dep.context_length, 1, **kw)[0].argv
    assert "--kv-cache-memory-bytes" in argv
    # A tag alone still refuses: nobody can say what its pull would bring.
    with pytest.raises(ValueError, match="Pin its row in Settings -> Engines"):
        launcher.image_id_for("vllm/vllm-openai:v0.35.0", ["spark-01"])


@pytest.mark.parametrize("runtime,change,said", [
    ("sglang", {"dtype": "nf4"}, "cannot load nf4 weights"),  # vLLM loads nf4
    ("sglang", {"architectures": ("MadeUpForCausalLM",)}, "MadeUpForCausalLM is not a Qwen4 architecture"),
    ("vllm", {"architectures": ("MadeUpForCausalLM",)}, "MadeUpForCausalLM is not a Qwen4 architecture"),
])
def test_an_approved_build_does_not_excuse_the_weights_or_the_architecture(
        runtime, change, said, tmp_path, monkeypatch):
    from backend.models.fit import qwen4_cache
    from backend.models.resolver import support
    from backend.models.resolver.stub import StubResolver
    from tests.unit.test_plan_preview import _preview_client

    resolution = replace(qwen_resolution(), architectures=("Qwen4MoeForConditionalGeneration",),
                         remote_code=True, max_position_embeddings=8192)
    if "dtype" in change:
        resolution = replace(resolution, shape=replace(resolution.shape, **change))
    else:
        resolution = replace(resolution, **change)
    ident = next(iter(qwen4_cache.QWEN4_SGLANG_IMAGES if runtime == "sglang" else qwen4_cache.QWEN4_IMAGES))
    monkeypatch.setattr(StubResolver, "resolve_full", lambda *args, **kwargs: resolution)
    monkeypatch.setattr(qwen4_cache, "require_qwen4_launch", lambda *args, **kwargs: None)
    support.clear_probes()
    with _preview_client(tmp_path) as client:
        adapter = client.app.state.ctx.deps.deployments.adapter
        for target in (adapter, adapter._real):
            monkeypatch.setattr(target, "image_id_for", lambda *args: ident, raising=False)
        out = client.post("/api/plan", json={
            "model_id": resolution.shape.model_id, "context": 4096, "concurrency": 1,
            "trust_remote_code": True, "runtime": runtime})
    assert out.status_code == 400 and said in out.text, out.text


def test_the_qwen4_sglang_digest_is_approved_under_both_image_stores():
    from backend.models.Drate_infrince import catalog
    from backend.models.fit.qwen4_cache import qwen4_image_approved

    refs = [r.image for r in catalog.load("sglang")[0] if "sglang:qwen4@" in r.image]
    assert refs and all(qwen4_image_approved("sglang", ref.partition("@")[2]) for ref in refs)
    # The index's amd64 build, which is what overlay2 reports after the pull.
    assert qwen4_image_approved(
        "sglang", "sha256:108b438b4216ebaa08fa59786403ca472229887e31542a171fdf0f79029350a6")


@pytest.mark.parametrize("pulled,ok", [
    (None, False),
    ("sha256:e10b42ec939ba86a21e165359a361d0e98ef3c452b58a2375373d8645ade4291", True),
    ("sha256:981b5a0b7094e5c1db8484ea2d8ec45623f001fb2668c223fb89fa27a63e5d5a", False),
])
def test_what_the_pull_brought_is_checked_before_qwen4_starts(pulled, ok, monkeypatch):
    """The classic store names a pulled build by config id, not by the digest in
    the reference, so the two ids differ for one build; any other is refused."""
    from backend.models.Drate_infrince import prepare
    from backend.models.Drate_infrince.launcher import LaunchError
    from tests.unit.test_launcher import IMAGE, _launcher

    launcher, agent = _launcher(fx.SPARK_01)
    agent.script["GET spark-01 /agent/images"] = (200, {IMAGE: {"present": False}})
    monkeypatch.setattr(prepare, "prepare_node", lambda *a, **k: pulled)
    dep = qualified_deployment()
    kw = dict(kv_dtype="fp8", engine_options=dep.engine_options,
              kv_cache_memory_bytes=dep.fit.breakdown.kv_cache)
    args = (dep.plan, dep.shape, "vllm", dep.context_length, 1)
    if not ok:
        with pytest.raises(LaunchError, match="image identity changed"):
            launcher.launch(*args, **kw)
        return
    launcher.launch(*args, **kw)
    started = [body for verb, node, path, body in agent.calls if path == "/agent/workloads"]
    assert started and started[0]["image"] == pulled


@pytest.mark.parametrize("key", ["gb10", "rtx4090", "h100"])
def test_a_machines_default_vllm_is_a_build_qwen4_is_approved_on(key, tmp_path):
    """A Spark was refused on its own default: the row named a moving tag, and
    each node kept the older build it had under it. A digest cannot move."""
    from backend.models.Drate_infrince import catalog
    from backend.models.Drate_infrince.platform import derive
    from backend.models.fit.qwen4_cache import QWEN4_IMAGES
    from tests.Drate_infrince_data.cases import platform_profile

    rows, problems = catalog.load("vllm", root=tmp_path)
    assert not problems
    image = catalog.select("vllm", derive(platform_profile(key)[0]), rows=rows).image
    assert image.partition("@")[2] in QWEN4_IMAGES
