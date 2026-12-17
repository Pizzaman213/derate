"""Weights and KV cache kept in the machine's own memory (`fit/offload.py`).

Until 2026-12-15 derate had no setting for either, so the gate charged every
weight to the card and turned down models that offloading would let in."""

from __future__ import annotations

import dataclasses
import types

import pytest

from backend.contracts import EngineOptions, FitRequest, HostRoom, Verdict
from backend.models.Drate_infrince import flags
from backend.models.fit import offload
from backend.models.fit.calculator import FitCalculator
from tests import fixtures as fx
from tests.unit.test_fit import make_plan

GIB = 2**30
NODE = fx.WS_3090
DENSE = dataclasses.replace(
    fx.QWEN3_30B_A3B, num_experts=0, num_experts_per_token=0, active_params=None, routed_expert_params=0)
MOE = dataclasses.replace(fx.QWEN3_30B_A3B, routed_expert_params=int(fx.QWEN3_30B_A3B.total_params * 0.9))
ROOM = (HostRoom(NODE.node_id, 50 * GIB, 30 * GIB),)


def check(shape=DENSE, node=NODE, weights=26 * GIB, plan=None, **kw):
    kw.setdefault("host_free_bytes", (HostRoom(node.node_id, 50 * GIB, 30 * GIB),))
    return FitCalculator().check(FitRequest(
        shape=shape, context_length=4096, max_concurrent_seqs=1, kv_dtype="auto",
        plan=plan or make_plan(node_ids=[node.node_id]), weight_bytes=weights, **kw), [node])


def test_offloaded_weights_come_off_the_card_and_a_refused_model_fits():
    plain, moved = check(), check(offload_weight_bytes=8 * GIB)
    assert plain.verdict is Verdict.WONT_FIT and moved.ok
    assert plain.breakdown.weights - moved.breakdown.weights == 8 * GIB
    assert [w for w in moved.warnings if "8.0 GiB of weights" in w and NODE.node_id in w]


def test_a_refusal_offers_the_offload_that_would_fit_and_only_then():
    offer = "keep 5 GiB of its weights in the machine's own memory (cpu_offload_gb, far slower to answer)"
    refused = check()
    assert refused.verdict is Verdict.WONT_FIT and offer in refused.reason
    assert check(offload_weight_bytes=5 * GIB).ok
    assert "GiB of its experts in the machine's own memory (cpu_offload_gb with cpu_offload_experts" in check(MOE).reason
    assert "cpu_offload_gb" not in check(host_free_bytes=()).reason
    assert "cpu_offload_gb" not in check(host_free_bytes=(HostRoom(NODE.node_id, 4 * GIB, 30 * GIB),)).reason
    assert "cpu_offload_gb" not in check(runtime="sglang").reason
    assert "cpu_offload_gb" not in check(node=fx.SPARK_01, weights=200 * GIB).reason


def test_only_what_the_engine_moves_is_taken_off():
    """vLLM moves decoder layers; the embeddings and the head stay."""
    result = check(weights=10 * GIB, offload_weight_bytes=100 * GIB)
    stays = 2 * DENSE.vocab_size * DENSE.hidden_size * max(2.0, DENSE.bytes_per_param())
    assert result.breakdown.weights == pytest.approx(stays, rel=0.01)


def test_experts_only_moves_no_more_than_the_experts():
    others = (MOE.total_params - MOE.routed_expert_params) * max(2.0, MOE.bytes_per_param())
    least, most = offload.moved_weight_bytes(MOE, make_plan(), 16 * GIB, 16 * GIB, experts_only=True)
    assert least == pytest.approx(max(0, 16 * GIB - others), rel=0.01) and most == 16 * GIB


def test_the_busiest_stage_keeps_more_than_an_even_share():
    """33 layers over 4 stages: one holds 9, not 8.25."""
    uneven = dataclasses.replace(MOE, num_layers=33)
    others = (MOE.total_params - MOE.routed_expert_params) * max(2.0, MOE.bytes_per_param())
    least, _ = offload.moved_weight_bytes(uneven, make_plan(pp=4), 16 * GIB, 16 * GIB, experts_only=True)
    assert least == pytest.approx(16 * GIB - others * 9 / 33, rel=0.01)


def test_what_derate_cannot_see_is_charged_to_both_sides():
    """A mixture whose other weights are priced above the whole rank: nothing is
    sure to leave the card, and the engine still moves what it was told to. It
    was neither checked against the host nor stripped of its full-card speed."""
    odd = dataclasses.replace(MOE, routed_expert_params=MOE.total_params // 10)
    kw = dict(shape=odd, weights=16 * GIB, offload_weight_bytes=8 * GIB, offload_experts_only=True)
    held = check(**kw)
    assert held.breakdown.weights == check(odd, weights=16 * GIB).breakdown.weights
    assert held.predicted_decode_tps is None and held.decode_basis == offload.NO_SPEED
    assert [w for w in held.warnings if "can be sure of only" in w and "charges it for the rest" in w]
    small = check(host_free_bytes=(HostRoom(NODE.node_id, 6 * GIB, 30 * GIB),), **kw)
    assert small.limiting_term == "host_memory" and "takes up to 16.0 GiB" in small.reason


def test_weights_quantized_while_loading_stay_on_the_card():
    """vLLM's offloader skips what online quantization creates."""
    options = EngineOptions(cpu_offload_gb=8)
    assert "keeps the weights it quantizes" in offload.options_refusal(DENSE, options, quantized_online=True)
    assert offload.options_refusal(DENSE, options) is None
    assert "cpu_offload_gb" in check().reason
    assert "cpu_offload_gb" not in check(quantized_online=True).reason


def test_every_search_charges_the_offload_as_check_does():
    fit, plan = FitCalculator(), make_plan(node_ids=[NODE.node_id])
    kw = dict(offload_weight_bytes=8 * GIB, host_free_bytes=ROOM)
    ctx = fit.max_context(DENSE, plan, [NODE], 1, "auto", 26 * GIB, **kw)
    assert ctx == check(offload_weight_bytes=8 * GIB).max_context_that_fits > 0
    assert fit.max_seqs(DENSE, plan, [NODE], 4096, "auto", 64, 26 * GIB, **kw) > 0


@pytest.mark.parametrize("kw, what, takes, fix", [
    (dict(offload_weight_bytes=8 * GIB), "8.0 GiB of weights", 16,
     "Lower cpu_offload_gb to at most 2, or free memory on that machine."),
    (dict(offload_kv_bytes=9 * GIB), "9.0 GiB of KV cache", 9, "Lower kv_offload_gb to at most 4."),
    (dict(offload_weight_bytes=8 * GIB, offload_kv_bytes=9 * GIB), "8.0 GiB of weights and 9.0 GiB of KV cache", 25,
     "Leave cpu_offload_gb out and lower kv_offload_gb to at most 4, or free memory on that machine."),
])
def test_the_host_has_to_hold_what_is_offloaded(kw, what, takes, fix):
    """Pinning rounds each tensor up to a power of two, so weights count double."""
    result = check(weights=16 * GIB, host_free_bytes=(HostRoom(NODE.node_id, 7 * GIB, 30 * GIB),), **kw)
    assert result.verdict is Verdict.WONT_FIT and result.limiting_term == "host_memory"
    assert result.reason == (
        f"Won't fit: keeping {what} off the GPU takes up to {takes}.0 GiB of {NODE.node_id}'s own memory, "
        f"which has 4.0 GiB to spare beside the engine itself. {fix}")


def test_a_smaller_offload_is_advised_only_where_the_card_then_takes_the_model():
    """"Offload less" was said where every smaller amount was refused too."""
    room = dict(host_free_bytes=(HostRoom(NODE.node_id, 7 * GIB, 30 * GIB),))
    refused = check(weights=30 * GIB, offload_weight_bytes=14 * GIB, **room)
    assert refused.reason.endswith(
        "The most it can take is 2 GiB a GPU, and the model does not fit the card with so little moved: "
        "free memory on that machine, or serve a smaller quantization.")
    assert check(weights=30 * GIB, offload_weight_bytes=14 * GIB).ok  # with the memory freed
    # And the amount that is named is one the gate takes.
    named = check(weights=22 * GIB, offload_weight_bytes=14 * GIB, **room).reason
    assert "Lower cpu_offload_gb to at most 2," in named
    assert check(weights=22 * GIB, offload_weight_bytes=2 * GIB, **room).ok


def test_the_kv_tier_has_to_fit_in_shared_memory():
    """vLLM maps it as a file in /dev/shm, which the host sizes at half its memory."""
    result = check(weights=10 * GIB, offload_kv_bytes=40 * GIB)
    assert result.limiting_term == "host_memory"
    assert result.reason == (
        "Won't fit: vLLM keeps offloaded KV cache in shared memory, which Linux limits to half of a machine's "
        f"own. {NODE.node_id} has 30.0 GiB of it free, and 40.0 GiB is asked for. Lower kv_offload_gb to at most 30.")
    assert check(weights=10 * GIB, offload_kv_bytes=30 * GIB).ok
    full = (HostRoom(NODE.node_id, 50 * GIB, 0),)
    assert check(weights=10 * GIB, offload_kv_bytes=GIB, host_free_bytes=full).reason.endswith("Leave kv_offload_gb out.")
    assert check(weights=10 * GIB, host_free_bytes=full).ok


def test_the_kv_tier_named_in_a_refusal_is_one_the_gate_takes():
    """Shared memory allows 30 GiB here and the machine has 5 to spare."""
    kw = dict(weights=10 * GIB, host_free_bytes=(HostRoom(NODE.node_id, 8 * GIB, 30 * GIB),))
    assert check(offload_kv_bytes=40 * GIB, **kw).reason.endswith(
        f"{NODE.node_id} also has only 5.0 GiB of memory to spare for it. Lower kv_offload_gb to at most 5.")
    assert check(offload_kv_bytes=5 * GIB, **kw).ok


def test_weights_and_cache_that_are_both_too_much_are_lowered_together():
    """Told to lower the weights only, the next answer refused the cache."""
    room = dict(weights=22 * GIB, host_free_bytes=(HostRoom(NODE.node_id, 20 * GIB, 10 * GIB),))
    refused = check(offload_weight_bytes=12 * GIB, offload_kv_bytes=14 * GIB, **room)
    assert refused.reason.endswith(
        f"{NODE.node_id} has only 10.0 GiB of shared memory free, where the cache goes. "
        "Lower cpu_offload_gb to at most 3 and lower kv_offload_gb to at most 10.")
    assert check(offload_weight_bytes=3 * GIB, offload_kv_bytes=10 * GIB, **room).ok


def test_a_cache_refusal_says_when_the_card_is_too_small_as_well():
    refused = check(weights=60 * GIB, offload_kv_bytes=40 * GIB)
    assert refused.limiting_term == "host_memory"
    assert refused.reason.endswith("to at most 30. The model does not fit the GPU as asked either.")


def test_a_host_refusal_cannot_be_overridden():
    """It offered "Serve anyway" and blamed the GPU's memory."""
    from backend.serving.gateway import livefit

    refused = check(weights=16 * GIB, offload_weight_bytes=8 * GIB,
                    host_free_bytes=(HostRoom(NODE.node_id, 4 * GIB, 2 * GIB),))
    assert refused.limiting_term == "host_memory"
    said = livefit.serve_decision(refused, refused, None)
    assert not said["allowed"] and said["overrides"] == [] and said["override_param"] is None
    assert livefit.serve_decision(check(weights=10 * GIB), refused, None)["overrides"]


def test_a_machine_with_room_is_tried_before_a_bigger_one_without():
    from backend.models.fit.charges import GateCharges
    from backend.models.planner import Ask, place

    roomy = dataclasses.replace(NODE, node_id="zz-roomy")
    rooms = (HostRoom(NODE.node_id, 4 * GIB, 2 * GIB), HostRoom("zz-roomy", 60 * GIB, 30 * GIB))
    for charges in (dict(offload_weight_bytes=8 * GIB), dict(offload_kv_bytes=8 * GIB)):
        found = place(Ask(
            shape=DENSE, nodes=[NODE, roomy], runtime="vllm", kv_dtype="auto", context=4096, concurrency=1,
            charges=GateCharges(weight_bytes=14 * GIB, host_free_bytes=rooms, **charges)), FitCalculator())
        assert found.plan.node_ids == ["zz-roomy"] and "the fewest GPUs" in found.plan.reason
    # What moves is what has to fit, not what was asked for: 40 GiB of a 14 GiB
    # model read as too much for both, and the first one was refused.
    found = place(Ask(
        shape=DENSE, nodes=[NODE, roomy], runtime="vllm", kv_dtype="auto", context=4096, concurrency=1,
        charges=GateCharges(weight_bytes=14 * GIB, host_free_bytes=rooms, offload_weight_bytes=40 * GIB)),
        FitCalculator())
    assert found.plan.node_ids == ["zz-roomy"] and "the fewest GPUs" in found.plan.reason


def test_unmeasured_host_memory_refuses_rather_than_guesses():
    result = check(weights=16 * GIB, host_free_bytes=(), offload_kv_bytes=4 * GIB)
    assert result.verdict is Verdict.WONT_FIT and result.limiting_term == "host_memory"
    assert result.reason == (
        f"Won't fit: derate has no reading of {NODE.node_id}'s own memory, so it cannot tell whether "
        "4.0 GiB of KV cache would go there. Update derate on that machine, or turn offloading off.")


def test_a_machine_with_one_memory_has_nowhere_to_offload_to():
    kw = dict(node=fx.SPARK_01, weights=16 * GIB)
    result = check(offload_weight_bytes=8 * GIB, **kw)
    assert result.verdict is Verdict.WONT_FIT and result.limiting_term == "host_memory"
    assert result.reason == (
        f"Won't fit: offloading frees nothing on {fx.SPARK_01.node_id}, whose GPU shares one memory with "
        "the rest of the machine. Turn offloading off.")
    assert result.breakdown.weights == check(**kw).breakdown.weights


def test_a_kv_offload_leaves_the_card_and_the_speed_alone():
    plain, kv = check(weights=10 * GIB), check(weights=10 * GIB, offload_kv_bytes=8 * GIB)
    assert kv.breakdown == plain.breakdown
    assert kv.predicted_decode_tps == plain.predicted_decode_tps
    assert [w for w in kv.warnings if "8.0 GiB of KV cache" in w]


def test_no_speed_is_predicted_for_offloaded_weights():
    result = check(offload_weight_bytes=8 * GIB)
    assert result.predicted_decode_tps is None and result.predicted_decode_tps_empty is None
    assert result.decode_basis == offload.NO_SPEED
    assert offload.NO_SPEED in result.reason and "memory bandwidth" not in result.reason


def test_two_ranks_on_one_machine_need_twice_the_host_memory():
    node = fx.TWO_5090
    result = check(node=node, weights=30 * GIB, plan=make_plan(tp=2, node_ids=[node.node_id]),
                   offload_weight_bytes=5 * GIB, host_free_bytes=(HostRoom(node.node_id, 15 * GIB, 30 * GIB),))
    assert result.limiting_term == "host_memory" and "10.0 GiB of weights" in result.reason


def test_the_options_are_rendered():
    tokens = flags.render_engine_options(
        EngineOptions(cpu_offload_gb=6, cpu_offload_experts=True, kv_offload_gb=8), original_window=None)
    assert tokens == ("--cpu-offload-gb", "6", "--kv-offloading-size", "8", "--cpu-offload-params", "experts")


@pytest.mark.parametrize("token", [
    "--cpu-offload-gb", "--cpu_offload_gb=6", "--cpu-offload-params", "--kv-offloading-size=8",
    "--offload-group-size", "--offload-params", "--offload-backend",
    "--kv-transfer-config.kv_connector=OffloadingConnector"])
def test_offload_flags_are_not_taken_as_free_text(token):
    """The gate does not read free text, so it charged the card for weights
    that were not there."""
    from backend.models.Drate_infrince.command import check_extra_args_safe

    with pytest.raises(ValueError, match="offload"):
        check_extra_args_safe([token])
    with pytest.raises(ValueError, match="a custom command cannot carry it"):
        check_extra_args_safe([token], field="custom_command")


def test_a_flag_file_is_refused_and_another_engines_flags_are_not():
    from backend.models.Drate_infrince.command import check_extra_args_safe

    with pytest.raises(ValueError, match="reads more flags from a file"):
        check_extra_args_safe(["--config=/cache/x.yaml"])
    check_extra_args_safe(["--reasoning", "off", "--no-kv-offload", "--config-format", "hf"])


@pytest.mark.parametrize("raw, said", [
    ({"cpu_offload_gb": 0}, "from 0.1 to 4096"),
    ({"kv_offload_gb": -1}, "from 0.1 to 4096"),
    ({"kv_offload_gb": 1e-10}, "from 0.1 to 4096"),
    ({"cpu_offload_experts": True}, "needs engine_options.cpu_offload_gb"),
    ({"kv_offload_gb": 8, "prefix_caching": False}, "prefix caching"),
])
def test_bad_offload_options_are_refused(raw, said):
    from backend.serving.gateway.internal_api import _parse_engine_options

    with pytest.raises(ValueError, match=said):
        _parse_engine_options({"engine_options": raw})


def test_experts_only_is_refused_for_a_model_without_experts():
    options = EngineOptions(cpu_offload_gb=6, cpu_offload_experts=True)
    assert offload.options_refusal(MOE, options) is None
    assert "has no experts" in offload.options_refusal(DENSE, options)


def test_a_graphics_card_machine_reports_its_own_memory(monkeypatch, tmp_path):
    """It read 0 until 2026-12-15, so nothing could say whether an offload fits."""
    from backend.cluster.registry.config import cpu_host_reserve
    from backend.cluster.registry.telemetry import read_telemetry
    from backend.serving.gateway import livefit
    from tests.unit.test_registry import RTX3090_ROWS, fake_host_memory, make_registry, probe_local, run

    fake_host_memory(monkeypatch, total=60 * GIB, available=50 * GIB, shared=4 * GIB)
    profile = probe_local(address="10.0.0.50", rows=RTX3090_ROWS)
    sample = run(read_telemetry(profile, now=5.0, rows=[["8192", "24576", "210.5", "68", "22"]]))
    assert (sample.host_memory_total, sample.host_memory_available) == (60 * GIB, 50 * GIB)
    assert sample.memory_used == 8 * GIB  # the card's, not the machine's

    registry = make_registry(tmp_path, local=profile)
    assert livefit.host_free(registry, [profile.node_id, "gone"]) == ()
    registry.apply_sample(profile.node_id, sample)
    spare = 50 * GIB - cpu_host_reserve(50 * GIB)
    assert livefit.host_free(registry, [profile.node_id]) == (HostRoom(profile.node_id, spare, 26 * GIB),)


def test_the_plan_route_charges_the_offload():
    from fastapi.testclient import TestClient

    from backend.serving.gateway.app import create_app
    from tests.unit.test_gateway import FakeRegistry, build_deps, node_state

    class Registry(FakeRegistry):
        def host_allocatable_or_none(self, node_id):
            return 40 * GIB, 30 * GIB

    deps = build_deps(registry=Registry([node_state(NODE)]))
    deps.fit = FitCalculator()
    body = {"model_id": "meta-llama/Llama-3.3-70B-Instruct", "context": 4096, "concurrency": 1}
    with TestClient(create_app(deps)) as client:
        plain = client.post("/api/plan", json=body).json()
        moved = client.post("/api/plan", json={**body, "engine_options": {"cpu_offload_gb": 8}}).json()
        experts = client.post("/api/plan", json={
            **body, "engine_options": {"cpu_offload_gb": 8, "cpu_offload_experts": True}})
    assert plain["fit"]["breakdown"]["weights"] - moved["fit"]["breakdown"]["weights"] == 8 * GIB
    assert moved["fit"]["predicted_decode_tps"] is None and moved["measured_decode"] is None
    assert experts.status_code == 400 and "has no experts" in experts.text


@pytest.mark.parametrize("extra, said", [
    ({"runtime": "sglang"}, "is a vLLM option"),
    ({"runtime": "vllm", "dtype": "mxfp4"}, "keeps the weights it quantizes"),
])
def test_the_plan_refuses_what_the_launch_would(extra, said):
    """SGLang has no flag for it, and planned as "fits" on weights it could not move."""
    from tests.unit.test_plan_preview import _client, _plan_body

    with _client() as client:
        r = client.post("/api/plan", json=_plan_body(engine_options={"cpu_offload_gb": 8}, **extra))
    assert r.status_code == 400 and said in r.text


def test_the_users_chart_says_why_there_is_no_rate():
    from tests.unit.test_plan_preview import _client, _plan_body

    with _client() as client:
        body = client.post("/api/plan/concurrency", json=_plan_body(
            contexts=[8192], engine_options={"cpu_offload_gb": 2}, model_id="Qwen/Qwen3-30B-A3B")).json()
    assert body["caveat"] == offload.NO_SPEED and body["bandwidth_gbps"] > 0
    assert all(p["ceiling_tps_each"] is None for p in body["series"][0]["points"])


def test_a_kv_figure_taken_with_a_host_tier_is_its_own():
    from backend.models.bench.kv_scrape import launch_key

    plain = launch_key(EngineOptions(), "vllm", [NODE])
    assert launch_key(EngineOptions(kv_offload_gb=8), "vllm", [NODE]) != plain
    assert launch_key(EngineOptions(cpu_offload_gb=8), "vllm", [NODE]) == plain


def test_a_machine_outside_the_plan_is_not_asked():
    tiny = (HostRoom("another", GIB, GIB),)
    assert check(weights=10 * GIB, offload_kv_bytes=8 * GIB, host_free_bytes=ROOM + tiny).ok


@pytest.mark.parametrize("total, available", [(-9, 50 * GIB), (60 * GIB, 10**400), (60 * GIB, 61 * GIB), (0, 5)])
def test_a_reading_that_cannot_be_one_is_no_reading(total, available):
    """One worker's bad figure broke planning for the whole cluster."""
    from backend.cluster.registry.telemetry import TelemetrySample, host_budget

    sample = TelemetrySample(ts=1.0, memory_used=0, memory_total=0, power_watts=0.0, temperature_c=0.0,
                             utilization_pct=0.0, host_memory_total=total, host_memory_available=available)
    assert host_budget(sample) is None


def test_an_offload_is_planned_where_it_frees_something():
    """The Spark has the most room, and nothing to gain."""
    from fastapi.testclient import TestClient

    from backend.serving.gateway.app import create_app
    from tests.unit.test_gateway import FakeRegistry, build_deps, node_state

    assert offload.able([fx.SPARK_01]) == [fx.SPARK_01]
    deps = build_deps(registry=FakeRegistry([node_state(fx.SPARK_01), node_state(NODE)]))
    deps.fit = FitCalculator()
    with TestClient(create_app(deps)) as client:
        plan = client.post("/api/plan", json={
            "model_id": "meta-llama/Llama-3.3-70B-Instruct", "runtime": "vllm", "context": 4096,
            "concurrency": 1, "engine_options": {"cpu_offload_gb": 8}}).json()
    assert plan["plan"]["node_ids"] == [NODE.node_id]
    assert "offloading frees nothing on spark-01" in str(plan)


def test_a_slow_copy_does_not_take_the_traffic():
    """With no predicted rate it was rated by the card's bandwidth, 936, beside a
    whole copy's 60 tok/s: every request went to the copy at 4 tok/s."""
    from backend.serving.gateway.strength import SOURCE_DEFAULT, local_strength
    from backend.serving.gateway.settings import GatewaySettings

    nobody = types.SimpleNamespace(peek=lambda _id: None)
    dep = types.SimpleNamespace(
        deployment_id="d-1", fit=types.SimpleNamespace(predicted_decode_tps=None),
        plan=types.SimpleNamespace(node_ids=[NODE.node_id]), engine_options=EngineOptions(cpu_offload_gb=6))
    score = local_strength(dep, nobody, {NODE.node_id: NODE}, GatewaySettings())
    assert (score.raw, score.source) == (1.0, SOURCE_DEFAULT)
