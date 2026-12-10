"""Qwen4 on SGLang: the recipe lmsysorg/sglang:qwen4 was measured with on an
RTX 5090 (DFlash2, PLE offload), its gate, its memory share and admission.
Split from test_qwen4_cache.py, whose fixtures it uses."""
from dataclasses import replace

import pytest

from backend.models.fit.qwen4_cache import qwen4_allocation
from tests import fixtures as fx
from tests.unit.test_qwen4_cache import (
    DRAFT,
    TABLES,
    _dflash,
    qualified_deployment,
    qwen_resolution,
)


# -- the SGLang recipe ------------------------------------------------------------

SGLANG_ID = "sha256:a574b8c4d271459718a64f9dacd5ba373fcd4e75ee99770abeab4203557eccbd"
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
    from backend.models.Drate_infrince.engines.sglang import (
        OUTSIDE_POOL_BYTES, OUTSIDE_POOL_BYTES_PER_TOKEN)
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
        reserve = OUTSIDE_POOL_BYTES + OUTSIDE_POOL_BYTES_PER_TOKEN * context
        assert raw_free * (1 - share(context)) >= reserve - 1
    assert share(96768) < share(32768)  # a longer prompt needs more room to prefill


def test_sglang_admission_without_a_draft_and_vllm_still_exact():
    """SGLang's reservation must cover the target with or without DFlash;
    vLLM's is handed to the engine and has to equal it."""
    from backend.contracts import EngineOptions
    from backend.serving.gateway.admission import AdmissionController
    from backend.serving.gateway.settings import GatewaySettings
    gate = AdmissionController(registry=None, fit=None, deployments=None,
                               settings=GatewaySettings(default_kv_dtype="fp16", kv_budget_fraction=1))
    dep = qualified_deployment(2)
    target = qwen4_allocation(dep.shape, dep.plan, dep.context_length, 2, "fp8").total_bytes

    def admitted(runtime, kv, speculative=None):
        dep.runtime, dep.speculative = runtime, speculative
        if runtime == "sglang":
            dep.image_id, dep.engine_options = SGLANG_ID, EngineOptions()
        dep.fit = replace(dep.fit, breakdown=replace(dep.fit.breakdown, kv_cache=kv))
        return gate.check(dep, {"prompt": [264]}).code != "physical_cache_unverified"

    assert admitted("sglang", target) and admitted("sglang", target + 1)
    assert not admitted("sglang", target - 1)
    assert admitted("sglang", target + 123_456_789, _dflash())
    dep = qualified_deployment(2)
    assert admitted("vllm", target) and not admitted("vllm", target + 1)


def test_the_sglang_recipe_refuses_any_draft_but_a_named_dflash_head():
    from dataclasses import replace as _replace
    from backend.contracts import SpeculativeMethod
    from backend.models.Drate_infrince.engines.sglang import qwen4 as recipe
    from types import SimpleNamespace
    from backend.contracts import EngineOptions
    base = dict(shape=qualified_deployment().shape, engine_options=EngineOptions(),
                max_concurrent_seqs=4, engram_disk_offload=False)
    assert "--speculative-algorithm" not in recipe.recipe_tokens(SimpleNamespace(**base, speculative=None))
    eagle = _replace(_dflash(), method=SpeculativeMethod.EAGLE3)
    with pytest.raises(ValueError, match="only with a named DFlash draft"):
        recipe.recipe_tokens(SimpleNamespace(**base, speculative=eagle))
    with pytest.raises(ValueError, match="only with a named DFlash draft"):
        recipe.recipe_tokens(SimpleNamespace(**base, speculative=_replace(_dflash(), model=None)))
    with pytest.raises(ValueError, match="at least one drafted token"):
        recipe.dflash_tokens(DRAFT, 0)
    # A model that is not Qwen4 gets none of it.
    plain = SimpleNamespace(**{**base, "shape": fx.QWEN3_30B_A3B}, speculative=None)
    assert recipe.recipe_tokens(plain) == []


def test_sglang_on_several_cards_leaves_the_room_on_every_card():
    """One card ticked out of two, or both: each card SGLang measures keeps
    the room the gate charged. The launch used to ask "a one-card machine?"
    of the registry's whole node and hand the cards the general 98%."""
    from types import SimpleNamespace
    from backend.models.deploy.manager import DeploymentManager
    gib = 1 << 30
    node = fx.TWO_5090
    state = SimpleNamespace(profile=node, memory_total=node.total_memory, memory_used=gib)
    mgr = DeploymentManager.__new__(DeploymentManager)
    mgr.registry = SimpleNamespace(rank_allocatable_or_none=lambda _id, _g, guardrail=None: 30 * gib)
    def share(gpu_ids):
        record = SimpleNamespace(deployment=SimpleNamespace(
            runtime="sglang", context_length=4096, plan=replace(fx.single_node_plan(), gpu_ids=gpu_ids),
            fit=SimpleNamespace(breakdown=SimpleNamespace(total=20 * gib, framework_overhead=gib))))
        return mgr._sglang_discrete_share(record, node.node_id, state, device=32 * gib)
    assert share(None) is not None and share((0,)) is not None
    assert share(None) == share((0,))  # identical cards, identical reading


def test_plan_and_command_agree_on_a_parser_when_no_runtime_is_named(tmp_path):
    """With no runtime the planner serves on vLLM, so a name only SGLang
    registers is refused at the plan, not accepted there and refused at the
    command and the launch."""
    from tests.unit.test_plan_preview import _preview_client
    from tests.unit.test_speculative import _plan_body
    body = _plan_body(engine_options={"tool_call_parser": "deepseekv3"})  # SGLang's spelling
    with _preview_client(tmp_path) as client:
        plan = client.post("/api/plan", json=body)
        command = client.post("/api/plan/command", json=body)
    assert plan.status_code == command.status_code == 400
    assert "deepseekv3" in plan.text


@pytest.mark.parametrize("runtime", [5, ["sglang"], {"name": "vllm"}, True])
def test_a_runtime_that_is_not_a_name_is_a_400(runtime, tmp_path):
    from tests.unit.test_plan_preview import _preview_client
    from tests.unit.test_speculative import _plan_body
    with _preview_client(tmp_path) as client:
        response = client.post("/api/plan", json=_plan_body(runtime=runtime))
    assert response.status_code == 400
    assert "runtime" in response.text


def test_the_sglang_recipe_never_renders_a_flag_twice():
    from collections import Counter

    from backend.contracts import EngineOptions
    for speculative in (None, _dflash()):
        for options in (None, EngineOptions(reasoning_parser="qwen4", tool_call_parser="qwen4"),
                        EngineOptions(reasoning_parser="qwen3")):
            _image, argv = _sglang_preview(speculative, engine_options=options)
            flags = Counter(token for token in argv if token.startswith("--"))
            assert [f for f, n in flags.items() if n > 1] == [], argv
