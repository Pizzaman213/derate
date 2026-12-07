"""Pinned Qwen4 geometry and physical cache, independently calculated oracles."""
import json
from dataclasses import replace

import pytest

from backend.contracts import Deployment, DeploymentState
from backend.models.deploy.store import decode, encode
from backend.models.fit import FitCalculator, memory_breakdown, min_nodes_required
from backend.models.fit.qwen4_cache import qwen4_allocation
from backend.models.resolver import ModelResolver
from backend.models.resolver.cache import from_dict, to_dict
from backend.models.resolver.config_map import map_config
from backend.models.resolver.qwen4_layout import from_json
from tests import fixtures as fx

FACTS = (10, 30, 49152, 2097152, 128, 4, 1, 147456)


def qwen_config():
    return dict(model_type="qwen4_moe_text", num_hidden_layers=40, hidden_size=2048,
                num_attention_heads=16, num_key_value_heads=2, head_dim=256,
                vocab_size=248320, intermediate_size=512, dtype="bfloat16",
                layer_types=(["linear_attention"] * 3 + ["full_attention"]) * 10,
                linear_num_key_heads=16, linear_num_value_heads=32,
                linear_key_head_dim=128, linear_value_head_dim=128,
                linear_conv_kernel_dim=4, mamba_ssm_dtype="float32",
                indexer_head_dim=128, indexer_kv_heads=1, indexer_compress_ratio=4,
                rope_parameters={"mrope_section": [11, 11, 10]}, ple_layer_ids=[2],
                hc_count=4, ngram_size=3, ple_conv_kernel_size=4)


def qwen_resolution():
    return ModelResolver().resolve_config(qwen_config(), "test/qwen4", dtype="nvfp4")


def test_geometry_and_persistence():
    res = qwen_resolution()
    assert res.shape.qwen4_cache == FACTS
    cached = json.loads(json.dumps(to_dict(res)))
    assert from_dict(cached).shape.qwen4_cache == FACTS
    dep = Deployment("d-q", "q", res.shape, fx.single_node_plan(), fx.fits(), "vllm",
                     DeploymentState.READY, "http://h:8100", 8192, 3, 1.0, None)
    stored = json.loads(json.dumps(encode(dep)))
    assert decode(stored).shape.qwen4_cache == FACTS
    for payload, read in ((cached, from_dict), (stored, decode)):
        payload["shape"]["qwen4_cache"][0] = True
        with pytest.raises(ValueError):
            read(payload)
    for missing in (None, "absent"):
        for payload, read in ((to_dict(res), from_dict), (encode(dep), decode)):
            payload["shape"]["qwen4_cache"] = None
            if missing == "absent":
                payload["shape"].pop("qwen4_cache")
            with pytest.raises(ValueError, match="profile is missing"):
                read(payload)


@pytest.mark.parametrize("key", ["layer_types", "linear_num_key_heads", "mamba_ssm_dtype",
                                 "indexer_head_dim", "rope_parameters", "ple_layer_ids"])
def test_missing_geometry_refuses(key):
    cfg = qwen_config()
    cfg.pop(key)
    with pytest.raises(KeyError, match="cannot budget Qwen4 cache"):
        map_config(cfg)


@pytest.mark.parametrize("value", [[], [1] * 8, [True] + list(FACTS[1:]), [*FACTS[:5], 1, 1, 1]])
def test_damaged_profile_refuses(value):
    with pytest.raises(ValueError):
        from_json(value, 40)


@pytest.mark.parametrize("context,seqs,total", [
    (8192, 3, 643399680), (1048576, 1, 11558215680), (1048576, 3, 34628689920),
])
def test_physical_oracles(context, seqs, total):
    shape, plan = qwen_resolution().shape, fx.single_node_plan()
    allocation = qwen4_allocation(shape, plan, context, seqs, "fp8")
    assert allocation.shared_bytes == 22978560
    assert allocation.total_bytes == total
    breakdown, _ = memory_breakdown(shape, plan, context, seqs, "fp8", weight_bytes=123456789)
    assert breakdown.kv_cache == total
    assert breakdown.weights == 123456789


def test_page_boundary_and_fit_search():
    shape, plan = qwen_resolution().shape, fx.single_node_plan()
    before = qwen4_allocation(shape, plan, 2112, 1, "fp8")
    after = qwen4_allocation(shape, plan, 2113, 1, "fp8")
    assert after.total_bytes - before.total_bytes == 22978560
    breakdown, _ = memory_breakdown(shape, plan, 8192, 3, "fp8", weight_bytes=123456789)
    assert FitCalculator().max_seqs(
        shape, plan, [fx.SPARK_01], 8192, "fp8", 8, weight_bytes=123456789,
        allocatable={fx.SPARK_01.node_id: breakdown.total},
    ) == 3
    assert min_nodes_required(shape, fx.SPARK_01, 8192, 3, "fp8",
                              usable=breakdown.total - 1, weight_bytes=123456789) == -1
    with pytest.raises(ValueError):
        memory_breakdown(replace(shape, qwen4_cache=(1,) * 8), plan, 8192, 1, "fp8")


@pytest.mark.parametrize("degree", ["tensor_parallel", "pipeline_parallel", "expert_parallel", "data_parallel"])
def test_unsupported_degrees_refuse(degree):
    with pytest.raises(ValueError, match="TP=PP=EP=DP=1"):
        qwen4_allocation(qwen_resolution().shape, replace(fx.single_node_plan(), **{degree: 2}),
                         8192, 1, "fp8")


def qualified_deployment(concurrency=1):
    from backend.contracts import EngineOptions
    from backend.models.fit.qwen4_cache import QWEN4_IMAGE_ID
    shape, plan = qwen_resolution().shape, fx.single_node_plan()
    allocation = qwen4_allocation(shape, plan, 1048576, concurrency, "fp8")
    return Deployment(
        "d-q", "q", shape, plan,
        replace(fx.fits(), breakdown=replace(fx.fits().breakdown, kv_cache=allocation.total_bytes)),
        "vllm", DeploymentState.READY, "http://h:8100", 1048576, concurrency, 1., None,
        kv_dtype="fp8", image_id=QWEN4_IMAGE_ID,
        engine_options=EngineOptions(prefix_caching=False, max_num_batched_tokens=2048),
    )


@pytest.mark.parametrize("concurrency", [1, 3])
def test_whole_slot_admission_and_release(concurrency):
    from backend.serving.gateway.admission import AdmissionController
    from backend.serving.gateway.settings import GatewaySettings
    dep = qualified_deployment(concurrency)
    gate = AdmissionController(registry=None, fit=None, deployments=None,
                               settings=GatewaySettings(default_kv_dtype="fp16", kv_budget_fraction=1))
    for _ in range(concurrency):
        decision = gate.check(dep, {"prompt": [264]})
        assert decision.ok
        gate.commit(dep.deployment_id, decision.kv_bytes)
    assert gate.check(dep, {"prompt": [264]}).status == 429
    gate.release(dep.deployment_id, decision.kv_bytes)
    assert gate.check(dep, {"prompt": [264]}).ok
    gate.release(dep.deployment_id, gate.committed(dep.deployment_id))
    for body in ({"prompt": ["a", "b"], "n": 2}, {"prompt": [264], "best_of": 9}):
        decision = gate.check(dep, body)
        assert decision.ok
        assert decision.kv_bytes == concurrency * qwen4_allocation(
            dep.shape, dep.plan, 1048576, concurrency, "fp8").sequence_bytes
    for fraction in (0, .1):
        gate._settings.kv_budget_fraction = fraction
        assert gate.check(dep, {"prompt": [264]}).status == 429
    for value in (1, None, "bad", float("nan"), float("inf")):
        dep.fit = replace(dep.fit, breakdown=replace(dep.fit.breakdown, kv_cache=value))
        assert gate.check(dep, {"prompt": [264]}).code == "physical_cache_unverified"


@pytest.mark.parametrize("changes", [
    {"image_id": ""}, {"image_id": "sha256:wrong"}, {"kv_dtype": "fp16"},
    {"extra_args": ("--dtype", "float32")}, {"custom_command": ("vllm",)},
    {"speculative_tokens": 1},
    {"engine_options": {"prefix_caching": None}}, {"engine_options": {"max_num_batched_tokens": 4096}},
    {"engine_options": {"rope_factor": 2}}, {"engine_options": {"language_model_only": True}},
    {"engine_options": {"env": (("VLLM_USE_V1", "0"),)}},
])
def test_unqualified_recipe_refuses(changes):
    from backend.models.fit.qwen4_cache import require_qwen4_launch
    if "engine_options" in changes:
        changes = {**changes, "engine_options": replace(qualified_deployment().engine_options, **changes["engine_options"])}
    dep = replace(qualified_deployment(), **changes)
    with pytest.raises(ValueError, match="Qwen4 requires"):
        require_qwen4_launch(dep.shape, dep.plan, dep.runtime, dep.image_id, dep.kv_dtype,
                             dep.engine_options, dep.speculative, dep.speculative_tokens,
                             dep.extra_args, dep.custom_command)


def test_launch_binds_prepared_identity_and_reservation():
    from backend.models.Drate_infrince.launcher import LaunchError
    from tests.unit.test_launcher import _launcher, IMAGE
    dep = qualified_deployment()
    launcher, agent = _launcher(fx.SPARK_01)
    def presence(ident):
        return 200, {IMAGE: {"present": True, "image_id": ident}}
    args = (dep.plan, dep.shape, "vllm", dep.context_length, 1)
    kw = dict(kv_dtype="fp8", engine_options=dep.engine_options,
              kv_cache_memory_bytes=dep.fit.breakdown.kv_cache)
    agent.script["GET spark-01 /agent/images"] = presence(dep.image_id)
    with pytest.raises(ValueError, match="reservation"):
        launcher.preview(*args, **{**kw, "kv_cache_memory_bytes": 1})
    preview = launcher.preview(*args, **kw)[0]
    assert preview.argv[preview.argv.index("--kv-cache-memory-bytes") + 1] == str(kw["kv_cache_memory_bytes"])
    agent.script["GET spark-01 /agent/images"] = [presence(dep.image_id), presence("sha256:changed")]
    with pytest.raises(LaunchError, match="identity changed"):
        launcher.launch(*args, **kw)
    assert not agent.of("POST", r"^/agent/workloads$")
    agent.script["GET spark-01 /agent/images"] = presence(dep.image_id)
    result = launcher.launch(*args, **kw)
    assert result.starts[0].image == dep.image_id
    assert result.starts[0].argv[result.starts[0].argv.index("--kv-cache-dtype") + 1] == "fp8"
