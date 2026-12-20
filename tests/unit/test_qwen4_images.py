"""Which images Qwen4 launches on: any whose engine loads it. Every machine's
default vLLM does, and a node that lacks that image pulls it."""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests import fixtures as fx
from tests.unit.test_qwen4_cache import qualified_deployment, qwen_resolution


@pytest.mark.parametrize("serves,ok", [("Qwen4MoeForConditionalGeneration", True), ("LlamaForCausalLM", False)])
def test_the_engines_own_list_decides_not_a_list_of_builds(serves, ok, tmp_path, monkeypatch):
    """Any build may run Qwen4; one whose registry lacks it is still refused."""
    from backend.models.resolver import support
    from backend.models.resolver.imageprobe import ImageProbe
    from backend.models.resolver.stub import StubResolver
    from tests.unit.test_plan_preview import _preview_client

    resolution = replace(qwen_resolution(), architectures=("Qwen4MoeForConditionalGeneration",),
                         remote_code=True, max_position_embeddings=8192)
    monkeypatch.setattr(StubResolver, "resolve_full", lambda *args, **kwargs: resolution)
    monkeypatch.setattr(StubResolver, "supported_by", lambda self, shape, runtime: support.evaluate_runtime(
        runtime, resolution.architectures, shape.dtype).as_tuple())
    with _preview_client(tmp_path) as client:
        image = client.app.state.ctx.deps.deployments.adapter.image_for("vllm", ["spark-01"])
        monkeypatch.setitem(support._PROBED, "vllm", ImageProbe(
            "vllm", image, "sha256:never-listed-anywhere", "9.9.9", frozenset({serves})))
        planned = client.post("/api/plan", json={
            "model_id": resolution.shape.model_id, "context": 4096, "concurrency": 1,
            "trust_remote_code": True})
    assert planned.status_code == 200, planned.text
    assert ("is not in the model registry" in planned.text) is not ok, planned.text
    if not ok:
        assert planned.json()["serve"]["allowed"] is False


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


@pytest.mark.parametrize("runtime,change,said", [
    ("sglang", {"dtype": "nf4"}, "cannot load nf4 weights"),  # vLLM loads nf4
    ("sglang", {"architectures": ("MadeUpForCausalLM",)}, "MadeUpForCausalLM is not a Qwen4 architecture"),
    ("vllm", {"architectures": ("MadeUpForCausalLM",)}, "MadeUpForCausalLM is not a Qwen4 architecture"),
])
def test_an_unread_build_does_not_excuse_the_weights_or_the_architecture(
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
    monkeypatch.setattr(StubResolver, "resolve_full", lambda *args, **kwargs: resolution)
    monkeypatch.setattr(qwen4_cache, "require_qwen4_launch", lambda *args, **kwargs: None)
    support.clear_probes()
    with _preview_client(tmp_path) as client:
        out = client.post("/api/plan", json={
            "model_id": resolution.shape.model_id, "context": 4096, "concurrency": 1,
            "trust_remote_code": True, "runtime": runtime})
    assert out.status_code == 400 and said in out.text, out.text


@pytest.mark.parametrize("key", ["gb10", "rtx4090", "h100"])
def test_a_machines_default_vllm_is_the_qwen4_commit_by_digest(key, tmp_path):
    """A Spark was refused on its own default: the row named a moving tag, and
    each node kept the older build it had under it. A digest cannot move."""
    from backend.models.Drate_infrince import catalog
    from backend.models.Drate_infrince.platform import derive
    from tests.Drate_infrince_data.cases import platform_profile

    rows, problems = catalog.load("vllm", root=tmp_path)
    assert not problems
    image = catalog.select("vllm", derive(platform_profile(key)[0]), rows=rows).image
    assert image.partition("@")[2] in {
        "sha256:011deb92ae13b2694c4126927ed14a91cccb8ca45fa9af7c0004093e69907edf",
        "sha256:962500dbd74500dcedbb3fa25ade51912e33fe06794fb2dc58b2432acf5ae344"}
