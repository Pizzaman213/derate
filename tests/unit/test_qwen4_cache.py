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


@pytest.mark.parametrize("validated", [True, False])
def test_detail_recommends_only_validated_geometry_and_request_previews(tmp_path, monkeypatch, validated):
    """The actual detail response must survive the real planner and renderer."""
    from backend.models.planner import Planner
    from backend.models.resolver import support
    from backend.models.resolver.imageprobe import ImageProbe
    from backend.models.resolver.stub import StubResolver
    from backend.models.fit.qwen4_cache import QWEN4_IMAGE_ID
    from tests.unit.test_plan_preview import _preview_client

    resolution = replace(
        qwen_resolution(), architectures=("Qwen4MoeForConditionalGeneration",),
        remote_code=True, max_position_embeddings=8192,
    )
    if not validated:
        # Even a matching name/architecture is not sufficient.
        resolution = replace(resolution, shape=replace(resolution.shape, qwen4_cache=None))
    monkeypatch.setattr(StubResolver, "resolve_full", lambda *args, **kwargs: resolution)
    with _preview_client(tmp_path) as client:
        ctx = client.app.state.ctx
        ctx.deps = replace(ctx.deps, planner=Planner())
        adapter = ctx.deps.deployments.adapter
        image = adapter.image_for("vllm", ["spark-01"])
        monkeypatch.setattr(adapter, "image_id_for", lambda *args: QWEN4_IMAGE_ID, raising=False)
        monkeypatch.setattr(adapter._real, "image_id_for", lambda *args: QWEN4_IMAGE_ID)
        monkeypatch.setitem(support._PROBED, "vllm", ImageProbe(
            "vllm", image, QWEN4_IMAGE_ID, "f8d35134",
            frozenset({"Qwen4MoeForConditionalGeneration"}),
        ))
        detail = client.get("/api/models/detail", params={"model_id": resolution.shape.model_id})
        assert detail.status_code == 200, detail.text
        recommendation = detail.json()["supported_launch"]
        if not validated:
            assert recommendation is None
            return
        assert recommendation["label"] == "Use supported Qwen4 settings"
        assert recommendation["image_id"] == QWEN4_IMAGE_ID
        request = recommendation["request"]
        assert request["model_id"] == resolution.shape.model_id
        assert request["context"] == 4096 and request["concurrency"] == 1
        assert request["engine_options"] == {
            "prefix_caching": False, "max_num_batched_tokens": 2048, "reasoning_parser": "qwen4",
            "tool_call_parser": "qwen4",
        }
        assert request["trust_remote_code"] is True
        assert "node_ids" not in request and "image" not in request
        for route in ("/api/plan", "/api/plan/command"):
            result = client.post(route, json=request)
            assert result.status_code == 200, result.text
        argv = result.json()["argv"]
        for flag, expected in (
            ("--max-model-len", "4096"), ("--max-num-seqs", "1"),
            ("--kv-cache-dtype", "fp8"), ("--max-num-batched-tokens", "2048"),
            ("--reasoning-parser", "qwen4"),
        ):
            assert argv[argv.index(flag) + 1] == expected
        assert "--no-enable-prefix-caching" in argv and "--trust-remote-code" in argv
        assert "--speculative-config" not in argv
        # Left to the planner -- the UI's Auto -- the one recipe is filled in.
        bare = {k: v for k, v in request.items() if k not in ("kv_dtype", "engine_options")}
        planned = client.post("/api/plan", json=bare)
        assert planned.status_code == 200, planned.text
        argv = client.post("/api/plan/command", json=bare).json()["argv"]
        assert argv[argv.index("--kv-cache-dtype") + 1] == "fp8"
        assert argv[argv.index("--max-num-batched-tokens") + 1] == "2048"
        assert "--no-enable-prefix-caching" in argv
        # Named, a contrary value is never overridden: refused by field.
        named = {**request,
                 "engine_options": {"prefix_caching": True, "max_num_batched_tokens": 4096}}
        refused = client.post("/api/plan", json=named)
        assert refused.status_code == 400, refused.text
        message = refused.json()["error"]["message"]
        for field in ("engine_options.prefix_caching", "engine_options.max_num_batched_tokens"):
            assert field in message
        refused = client.post("/api/plan", json={**request, "kv_dtype": "fp16"})
        assert refused.status_code == 400, refused.text
        assert "kv_dtype names fp16" in refused.json()["error"]["message"]
        wrong_image = "sha256:another-image"
        monkeypatch.setattr(adapter, "image_id_for", lambda *args: wrong_image)
        refused = client.post("/api/plan", json=request)
        assert refused.status_code == 400, refused.text
        assert "image_id" in refused.json()["error"]["message"]


def test_stale_parallelism_and_speculation_still_refused_with_field_names():
    from backend.contracts import SpeculativeMethod, SpeculativeSpec
    from backend.models.fit.qwen4_cache import require_qwen4_launch

    dep = qualified_deployment()
    with pytest.raises(ValueError) as caught:
        require_qwen4_launch(
            dep.shape, replace(dep.plan, tensor_parallel=2), dep.runtime,
            dep.image_id, dep.kv_dtype, dep.engine_options,
            SpeculativeSpec(SpeculativeMethod.NGRAM, 3, 0, 0), 0, (), (),
        )
    assert "parallelism.tensor_parallel" in str(caught.value)
    assert "speculative" in str(caught.value)


def test_catalogue_judges_qwen4_at_its_one_servable_kv_width():
    """The default fp16 used to raise inside qwen4_allocation: an "error" row."""
    from backend.models.fit.capacity import largest_runnable

    resolution = qwen_resolution()
    rows, _best = largest_runnable(
        [(resolution.shape, "qwen4", resolution.effective_weight_bytes())],
        [fx.SPARK_01], context=None, max_seqs=16, kv_dtype="fp16", ladder=(),
    )
    assert rows[0].verdict != "error", rows[0]
    assert rows[0].fits


def test_planner_places_qwen4_only_where_the_proved_image_is(tmp_path, monkeypatch):
    """Two machines, one holding the digest: the plan must land on that one."""
    from backend.models.planner import Planner
    from backend.models.resolver import support
    from backend.models.resolver.imageprobe import ImageProbe
    from backend.models.resolver.stub import StubResolver
    from backend.models.fit.qwen4_cache import QWEN4_IMAGE_ID, QWEN4_NIGHTLY
    from tests.unit.test_gateway import make_node_profile
    from tests.unit.test_plan_preview import _preview_client

    resolution = replace(
        qwen_resolution(), architectures=("Qwen4MoeForConditionalGeneration",),
        remote_code=True, max_position_embeddings=8192,
    )
    monkeypatch.setattr(StubResolver, "resolve_full", lambda *args, **kwargs: resolution)
    with _preview_client(tmp_path) as client:
        ctx = client.app.state.ctx
        ctx.deps = replace(ctx.deps, planner=Planner())
        ctx.deps.registry.states.insert(0, fx.node_state(make_node_profile("spark-00")))
        adapter = ctx.deps.deployments.adapter
        image = adapter.image_for("vllm", ["spark-01"])

        def image_id_for(_image, node_ids):
            return QWEN4_IMAGE_ID if list(node_ids) == ["spark-01"] else "sha256:other"

        monkeypatch.setattr(adapter, "image_id_for", image_id_for, raising=False)
        monkeypatch.setattr(adapter._real, "image_id_for", image_id_for)
        monkeypatch.setitem(support._PROBED, "vllm", ImageProbe(
            "vllm", image, QWEN4_IMAGE_ID, "f8d35134",
            frozenset({"Qwen4MoeForConditionalGeneration"}),
        ))
        body = {"model_id": resolution.shape.model_id, "context": 4096, "concurrency": 1,
                "trust_remote_code": True}
        for named in (None, ["spark-00", "spark-01"]):
            result = client.post("/api/plan", json={**body, **({"node_ids": named} if named else {})})
            assert result.status_code == 200, result.text
            out = result.json()
            assert out["plan"]["node_ids"] == ["spark-01"], out["plan"]
            warnings = out["placement"]["warnings"]
            assert any("spark-00" in w and QWEN4_NIGHTLY in w for w in warnings), warnings


@pytest.mark.parametrize("image_id", [
    # The upstream f8d35134 nightly an x86 machine (an RTX 5090) can actually
    # hold: config digest under overlay2, index digest under containerd.
    "sha256:f465c95474dafc03b91911e938bb9feb0b2f58b1c31e9fd62b9e95ac133129ad",
    "sha256:962500dbd74500dcedbb3fa25ade51912e33fe06794fb2dc58b2432acf5ae344",
])
def test_the_upstream_nightly_at_the_same_commit_qualifies(image_id):
    from backend.models.fit.qwen4_cache import require_qwen4_launch

    dep = qualified_deployment()
    require_qwen4_launch(
        dep.shape, dep.plan, dep.runtime, image_id, dep.kv_dtype, dep.engine_options,
        None, 0, (), (),
    )


def test_any_other_image_is_refused_with_what_to_pin():
    from backend.models.fit.qwen4_cache import QWEN4_NIGHTLY, require_qwen4_launch

    dep = qualified_deployment()
    with pytest.raises(ValueError) as caught:
        require_qwen4_launch(
            dep.shape, dep.plan, dep.runtime, "sha256:vllm-v0.34.0", dep.kv_dtype,
            dep.engine_options, None, 0, (), (),
        )
    message = str(caught.value)
    assert "image_id is sha256:vllm-v0.34.0" in message
    assert "upstream-nightly-f8d35134" in message and QWEN4_NIGHTLY in message


def test_the_catalogue_offers_the_qwen4_nightly_on_x86_but_never_by_default(tmp_path):
    from backend.models.Drate_infrince import catalog
    from backend.models.fit.qwen4_cache import QWEN4_NIGHTLY

    rows, errors = catalog.load("vllm", root=tmp_path)
    assert not errors
    assert [r.arch for r in rows if r.image == QWEN4_NIGHTLY] == ["amd64"]
    assert rows[-1].image == QWEN4_NIGHTLY


# -- n-gram PLE tables on a discrete card -------------------------------------

TABLES = 19 * 2**30
CHECKPOINT = 44 * 2**30


def test_tables_come_off_a_discrete_card_and_stay_on_a_unified_pool():
    from backend.models.fit.calculator import device_weight_bytes
    shape = replace(qwen_resolution().shape, host_table_bytes=TABLES)
    assert device_weight_bytes(shape, CHECKPOINT, fx.WS_3090) == CHECKPOINT - TABLES
    assert device_weight_bytes(shape, CHECKPOINT, fx.SPARK_01) == CHECKPOINT
    # Unmeasured tables, or nothing measured to take them from: unchanged.
    assert device_weight_bytes(qwen_resolution().shape, CHECKPOINT, fx.WS_3090) == CHECKPOINT
    assert device_weight_bytes(shape, None, fx.WS_3090) is None


def test_the_gate_charges_a_discrete_card_without_the_tables_and_says_so():
    from backend.contracts import FitRequest
    shape = replace(qwen_resolution().shape, host_table_bytes=TABLES)
    plan = fx.single_node_plan("ws-3090")
    req = FitRequest(shape=shape, context_length=8192, max_concurrent_seqs=1,
                     kv_dtype="fp8", plan=plan, weight_bytes=CHECKPOINT)
    with_tables = FitCalculator().check(replace(req, shape=qwen_resolution().shape), [fx.WS_3090])
    without = FitCalculator().check(req, [fx.WS_3090])
    assert with_tables.breakdown.weights - without.breakdown.weights == TABLES
    assert any("n-gram PLE tables stay off" in w for w in without.warnings)
    spark = FitCalculator().check(replace(req, plan=fx.single_node_plan()), [fx.SPARK_01])
    assert spark.breakdown.weights == with_tables.breakdown.weights
    assert not any("n-gram PLE" in w for w in spark.warnings)


def test_table_bytes_survive_both_stores():
    res = qwen_resolution()
    res = replace(res, shape=replace(res.shape, host_table_bytes=TABLES))
    assert from_dict(json.loads(json.dumps(to_dict(res)))).shape.host_table_bytes == TABLES
    dep = replace(qualified_deployment(), shape=res.shape)
    assert decode(json.loads(json.dumps(encode(dep)))).shape.host_table_bytes == TABLES


def test_table_bytes_are_read_from_the_shard_headers():
    from backend.models.resolver import weight_index
    from backend.models.resolver.hf import ModelInfo

    headers = {
        "a.safetensors": {"x.ple.ple_embedding.ngram_embedding.shard_0.weight":
                          {"dtype": "F8_E4M3", "shape": [4, 2], "data_offsets": [0, 8]},
                          "x.mlp.weight": {"dtype": "BF16", "shape": [2], "data_offsets": [8, 12]}},
        "b.safetensors": {"x.ple.ple_embedding.ngram_embedding.shard_1.weight":
                          {"dtype": "F8_E4M3", "shape": [8, 2], "data_offsets": [0, 16]}},
    }
    blobs = {}
    for name, header in headers.items():
        raw = json.dumps(header).encode()
        blobs[name] = len(raw).to_bytes(8, "little") + raw

    class Client:
        def read_range(self, model_id, name, start, length, revision="main"):
            return blobs[name][start:start + length]

    info = ModelInfo(model_id="o/r", sha="s", siblings=tuple(blobs), safetensors=None,
                     gguf=None, tags=())
    weight_map = {k: f for f, h in headers.items() for k in h}
    assert weight_index.host_table_bytes(Client(), info, weight_map, "s") == 24
    assert weight_index.host_table_bytes(Client(), info, {"x.mlp.weight": "a.safetensors"}, "s") is None


def test_a_discrete_card_reads_the_tables_from_disk_and_a_spark_does_not():
    from tests.unit.test_launcher import _launcher, IMAGE
    dep = qualified_deployment()
    shape = replace(dep.shape, host_table_bytes=TABLES)
    kw = dict(kv_dtype="fp8", engine_options=dep.engine_options,
              kv_cache_memory_bytes=dep.fit.breakdown.kv_cache)
    for profile, plan, expected in ((fx.WS_3090, fx.single_node_plan("ws-3090"), True),
                                    (fx.SPARK_01, dep.plan, False)):
        launcher, agent = _launcher(profile)
        image = launcher.image_for("vllm", list(plan.node_ids)) or IMAGE
        agent.script[f"GET {profile.node_id} /agent/images"] = (
            200, {image: {"present": True, "image_id": dep.image_id}})
        argv = launcher.preview(plan, shape, "vllm", dep.context_length, 1, **kw)[0].argv
        assert ("--engram-config" in argv) is expected
        if expected:
            assert argv[argv.index("--engram-config") + 1] == '{"disk_offload": true}'


# -- the SGLang recipe ------------------------------------------------------------

SGLANG_ID = "sha256:a574b8c4d271459718a64f9dacd5ba373fcd4e75ee99770abeab4203557eccbd"
DRAFT = "RadixArk/Qwen4-35B-A3B-Dflash2"


def _dflash(k=7):
    from backend.contracts import SpeculativeMethod, SpeculativeSpec
    return SpeculativeSpec(method=SpeculativeMethod.DFLASH, num_speculative_tokens=k,
                           draft_bytes=790_000_000, draft_params=400_000_000, model=DRAFT)


def _sglang_preview(speculative=None, profile=None, engine_options=None):
    from tests.unit.test_launcher import _launcher
    profile = profile or replace(fx.WS_3090, compute_capability="12.0", gpu_name="NVIDIA GeForce RTX 5090")
    dep = qualified_deployment()
    shape = replace(dep.shape, host_table_bytes=TABLES)
    launcher, agent = _launcher(profile)
    plan = fx.single_node_plan(profile.node_id)
    image = launcher.image_for("sglang", list(plan.node_ids))
    agent.script[f"GET {profile.node_id} /agent/images"] = (
        200, {image: {"present": True, "image_id": SGLANG_ID}})
    return image, launcher.preview(
        plan, shape, "sglang", 32768, 4, kv_dtype="fp8", speculative=speculative,
        trust_remote_code=True,
        **({"engine_options": engine_options} if engine_options is not None else {}),
        # What the manager hands SGLang: the gate's figure, which carries the
        # draft's cache when DFlash is on -- never the target-only allocation.
        kv_cache_memory_bytes=qwen4_allocation(shape, plan, 32768, 4, "fp8").total_bytes
        + (123_456_789 if speculative is not None else 0),
    )[0].argv


def test_sglang_renders_the_measured_qwen4_recipe_with_dflash2_on_a_5090():
    image, argv = _sglang_preview(_dflash())
    assert image.startswith("lmsysorg/sglang:qwen4@sha256:a574b8c4")
    joined = " ".join(argv)
    for pair in ("--kv-cache-dtype fp8_e4m3", "--qsa-indexer-dtype fp8_e4m3",
                 "--mamba-ssm-dtype bfloat16", "--cuda-graph-max-bs-decode 4",
                 "--reasoning-parser qwen4", "--tool-call-parser qwen4",
                 "--speculative-algorithm DFLASH", f"--speculative-draft-model-path {DRAFT}",
                 "--speculative-dflash-block-size 8", "--speculative-draft-kv-cache-dtype bf16"):
        assert pair in joined, pair
    for flag in ("--ple-offload-embedding", "--disable-radix-cache",
                 "--speculative-use-block-verification", "--trust-remote-code"):
        assert flag in argv, flag
    assert "--engram-config" not in argv  # vLLM's spelling never reaches SGLang
    plain = _sglang_preview()[1]
    assert "--speculative-algorithm" not in plain and "--ple-offload-embedding" in plain


def test_sglang_qwen4_takes_the_operators_parsers_and_defaults_to_its_own():
    from backend.contracts import EngineOptions
    argv = _sglang_preview(engine_options=EngineOptions(tool_call_parser="hermes"))[1]
    assert argv.count("--tool-call-parser") == 1 and argv.count("--reasoning-parser") == 1
    assert argv[argv.index("--tool-call-parser") + 1] == "hermes"
    assert argv[argv.index("--reasoning-parser") + 1] == "qwen4"


def test_sglang_qwen4_gate_names_what_is_wrong():
    from backend.contracts import EngineOptions, SpeculativeMethod, SpeculativeSpec
    from backend.models.fit.qwen4_cache import require_qwen4_launch
    shape, plan = qwen_resolution().shape, fx.single_node_plan()
    ok = dict(shape=shape, plan=plan, runtime="sglang", image_id=SGLANG_ID, kv_dtype="fp8",
              options=EngineOptions(), speculative=_dflash(), speculative_tokens=0,
              extra_args=(), custom_command=())
    require_qwen4_launch(**ok)
    require_qwen4_launch(**{**ok, "speculative": None})
    # The parsers move no memory, so the gate takes them.
    require_qwen4_launch(**{**ok, "options": EngineOptions(reasoning_parser="qwen3",
                                                            tool_call_parser="hermes")})
    with pytest.raises(ValueError, match="requires lmsysorg/sglang:qwen4"):
        require_qwen4_launch(**{**ok, "image_id": "sha256:other"})
    eagle = SpeculativeSpec(method=SpeculativeMethod.EAGLE3, num_speculative_tokens=3,
                            draft_bytes=1, draft_params=1, model="x/y")
    for change, field in ((dict(speculative=eagle), "speculative"),
                          (dict(kv_dtype="fp16"), "kv_dtype"),
                          (dict(options=EngineOptions(prefix_caching=False)), "engine_options"),
                          (dict(extra_args=("--x",)), "extra_args")):
        with pytest.raises(ValueError, match=field):
            require_qwen4_launch(**{**ok, **change})


def test_sglang_qwen4_defaults_leave_vllm_engine_options_alone():
    from backend.contracts import EngineOptions
    from backend.models.fit.qwen4_cache import qwen4_defaults
    shape = qwen_resolution().shape
    assert qwen4_defaults(shape, None, EngineOptions(), "fp16", "sglang") == (
        "fp8", EngineOptions(reasoning_parser="qwen4", tool_call_parser="qwen4"))
    assert qwen4_defaults(shape, None, EngineOptions(), "fp16")[1].max_num_batched_tokens == 2048


def test_only_qwen4_lets_sglang_speculate_and_take_fp8():
    from backend.models.Drate_infrince.flags import kv_cache_dtype_refusal, speculative_refusal
    assert speculative_refusal("sglang", "dflash", qwen4=True) is None
    assert speculative_refusal("sglang", "dflash") is not None
    assert speculative_refusal("sglang", "eagle3", qwen4=True) is not None
    assert kv_cache_dtype_refusal("sglang", "fp8", qwen4=True) is None
    assert kv_cache_dtype_refusal("sglang", "fp8") is not None


def test_a_draft_head_in_its_own_repo_is_downloaded_with_the_target(monkeypatch):
    from backend.models.Drate_infrince import prepare
    from backend.models.Drate_infrince.agentclient import NodeRef

    posted = []

    class Agent:
        def images_present(self, ref, images):
            return {images[0]: {"present": True, "image_id": "sha256:x"}}

        def post(self, ref, path, body):
            posted.append(body["repo"])
            return 202, {"job_id": f"j{len(posted)}", "status": "running"}

    class Ctx:
        image, image_source, speculative = "img", "catalog", _dflash()

    monkeypatch.setattr(prepare, "_poll_weights", lambda agent, ref, job, report: True)
    ref = NodeRef(node_id="n", host="n", agent_url="http://n", token="t")
    prepare.prepare_node(Agent(), ref, Ctx(), ("RadixArk/Qwen4-35B-A3B-NVFP4", None, None),
                         arch="amd64", deadline=1e18, report=None, clock=lambda: 0.0,
                         sleep=lambda s: None)
    assert posted == ["RadixArk/Qwen4-35B-A3B-NVFP4", DRAFT]


def test_a_changed_probe_script_misses_the_probe_cache(tmp_path, monkeypatch):
    from backend.models.resolver import imageprobe
    before = imageprobe._cache_path(tmp_path, "sglang", "sha256:abc")
    monkeypatch.setitem(imageprobe.SCRIPTS, "sglang", imageprobe.SCRIPTS["sglang"] + "\n# v2")
    assert imageprobe._cache_path(tmp_path, "sglang", "sha256:abc") != before


def test_the_sglang_probe_counts_qwen4s_config_time_rename():
    from backend.models.resolver import imageprobe
    script = imageprobe.SCRIPTS["sglang"]
    assert "_QWEN4_ARCHITECTURES" in script and "target in servable" in script


def test_a_cached_resolution_takes_the_verdict_of_the_probe_held_now():
    """Pinning an engine replaces its probe; a cached card must follow it."""
    from backend.models.resolver.imageprobe import ImageProbe
    from backend.models.resolver import support
    from backend.models.resolver.resolver import _refresh_support
    res = qwen_resolution()
    res.architectures = arch = ("Qwen4MoeForConditionalGeneration",)
    stale = lambda arches: ImageProbe(runtime="sglang", image="img", image_id="sha256:x",
                                      version="1", architectures=frozenset(arches))
    try:
        support.record_probe(stale(()))
        _refresh_support(res)
        assert not res.support.for_runtime("sglang").ok
        assert any(w.startswith("sglang: ") for w in res.warnings)
        facts = [w for w in res.warnings if not w.startswith(("sglang: ", "vllm: ", "tts: ", "llamacpp: "))]
        support.record_probe(stale(arch))
        _refresh_support(res)
        assert res.support.for_runtime("sglang").ok
        assert not any(w.startswith("sglang: ") for w in res.warnings)
        assert [w for w in res.warnings if w in facts] == facts
    finally:
        support.clear_probes()


def test_sglang_on_one_discrete_card_asks_for_the_pool_the_gate_approved():
    """RTX 5090, Qwen4 NVFP4 + DFlash2: the general formula asked for 0.90 and
    SGLang ended at 95% of the card, where the gateway stops admitting."""
    from types import SimpleNamespace
    from backend.contracts import DeviceClass
    from backend.models.deploy.manager import DeploymentManager
    gib = 1 << 30
    card, used = int(31.84 * gib), int(0.31 * gib)
    breakdown = SimpleNamespace(total=int(27.71 * gib), framework_overhead=1 * gib)
    state = SimpleNamespace(profile=SimpleNamespace(device_class=DeviceClass.DISCRETE, gpu_count=1),
                            memory_total=card, memory_used=used)
    mgr = DeploymentManager.__new__(DeploymentManager)
    mgr.registry = SimpleNamespace(get_node=lambda _id: state,
                                   allocatable_or_none=lambda _id: int((card - used) * 0.9))
    def share(runtime, device_class=DeviceClass.DISCRETE):
        state.profile.device_class = device_class
        return mgr._launch_utilization(SimpleNamespace(deployment=SimpleNamespace(
            plan=fx.single_node_plan("n"), runtime=runtime, fit=SimpleNamespace(breakdown=breakdown))))
    pool = share("sglang")
    expected = (breakdown.total - gib + DeploymentManager.KV_CACHE_LAUNCH_MARGIN_BYTES) / (card - used - gib)
    assert abs(pool - expected) < 1e-9 and pool < 0.89
    assert share("vllm") != pool  # vLLM's flag is a share of the total, untouched
    assert share("sglang", DeviceClass.GB10) == 0.90  # GB10 keeps the measured formula


def test_sglang_admission_takes_an_approved_cache_that_covers_the_draft():
    """DFlash's cache rides on the gate's figure, so SGLang's must cover the
    target's slots rather than equal them; vLLM's still has to match."""
    from backend.contracts import EngineOptions
    from backend.serving.gateway.admission import AdmissionController
    from backend.serving.gateway.settings import GatewaySettings
    dep = qualified_deployment(2)
    dep.runtime, dep.image_id, dep.speculative = "sglang", SGLANG_ID, _dflash()
    dep.engine_options = EngineOptions()
    target = qwen4_allocation(dep.shape, dep.plan, dep.context_length, 2, "fp8").total_bytes
    gate = AdmissionController(registry=None, fit=None, deployments=None,
                               settings=GatewaySettings(default_kv_dtype="fp16", kv_budget_fraction=1))
    for kv, ok in ((target + 123_456_789, True), (target, True), (target - 1, False),
                   (float("inf"), False), (None, False)):
        dep.fit = replace(dep.fit, breakdown=replace(dep.fit.breakdown, kv_cache=kv))
        assert (gate.check(dep, {"prompt": [264]}).code != "physical_cache_unverified") is ok, kv


def test_sglang_always_leaves_room_outside_its_pool_on_a_discrete_card():
    """At a 98% plan the fraction was 0.97 and graph capture ran out of memory."""
    from types import SimpleNamespace
    from backend.contracts import DeviceClass
    from backend.models.deploy.manager import DeploymentManager
    gib = 1 << 30
    card, used = int(31.84 * gib), int(0.43 * gib)
    state = SimpleNamespace(profile=SimpleNamespace(device_class=DeviceClass.DISCRETE, gpu_count=1),
                            memory_total=card, memory_used=used)
    mgr = DeploymentManager.__new__(DeploymentManager)
    mgr.registry = SimpleNamespace(get_node=lambda _id: state, allocatable_or_none=lambda _id: card - used)
    breakdown = SimpleNamespace(total=int(30.4 * gib), framework_overhead=gib)
    def share(context):
        return mgr._launch_utilization(SimpleNamespace(deployment=SimpleNamespace(
            plan=fx.single_node_plan("n"), runtime="sglang", context_length=context,
            fit=SimpleNamespace(breakdown=breakdown))))
    raw_free = card - used - gib
    for context in (32768, 96768):
        reserve = (DeploymentManager.SGLANG_OUTSIDE_POOL_BYTES
                   + DeploymentManager.SGLANG_PREFILL_BYTES_PER_TOKEN * context)
        assert raw_free * (1 - share(context)) >= reserve - 1
    assert share(96768) < share(32768)  # a longer prompt needs more room to prefill


def test_vllm_qwen4_defaults_name_both_parsers_and_the_build_accepts_them():
    """Unset, vLLM put the thinking in `content` and the <tool_call> blocks in
    plain text; and `qwen4` was missing from the tool-parser list, so naming it
    was refused."""
    from backend.contracts import EngineOptions
    from backend.models.Drate_infrince.flags import VLLM_REASONING_PARSERS, VLLM_TOOL_CALL_PARSERS
    from backend.models.fit.qwen4_cache import qwen4_defaults
    shape = qwen_resolution().shape
    options = qwen4_defaults(shape, None, EngineOptions(), "fp16")[1]
    assert (options.reasoning_parser, options.tool_call_parser) == ("qwen4", "qwen4")
    assert "qwen4" in VLLM_TOOL_CALL_PARSERS and "qwen4" in VLLM_REASONING_PARSERS
    named = qwen4_defaults(shape, None, EngineOptions(tool_call_parser="hermes"), "fp16")[1]
    assert named.tool_call_parser == "hermes"  # a named choice is kept
