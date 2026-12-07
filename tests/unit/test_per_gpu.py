"""A node with several GPUs is described, budgeted and chosen card by card.

Until 2026-12-03 the probe kept GPU 0's row times the count, telemetry summed
memory.used across cards, and the fit gate compared ONE rank's bytes with the
node's sum -- so a two-card box approved a load twice the size of either card.
These pin each layer: the probe's per-card facts, the wire, the live per-card
headroom, the gate's per-rank budget, the operator's selection, and the
`--gpus` the launch renders.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest

from backend.cluster.registry import probe as probe_mod
from backend.cluster.registry.serde import gpus_from_list, profile_from_dict, profile_to_dict
from backend.cluster.registry.telemetry import (
    TelemetrySample,
    gpu_allocatable_bytes,
    rank_allocatable_bytes_or_none,
    read_telemetry,
)
from backend.contracts import (
    DeviceClass,
    FitRequest,
    GpuDevice,
    ParallelismKind,
    ParallelismPlan,
    Verdict,
)
from backend.models.fit import FitCalculator
from backend.serving.gateway import internal_api
from tests.fixtures import QWEN3_30B_A3B, SPARK_01

GIB = 1024**3
MIB = 1024**2

# name, memory.total (MiB), driver, compute_cap, index, uuid -- PROBE_QUERY's order.
TWO_5090 = [
    ["NVIDIA GeForce RTX 5090", "32607", "580.95.05", "12.0", "0", "GPU-aaaa"],
    ["NVIDIA GeForce RTX 5090", "32607", "580.95.05", "12.0", "1", "GPU-bbbb"],
]
MIXED = [
    ["NVIDIA GeForce RTX 5090", "32607", "580.95.05", "12.0", "0", "GPU-aaaa"],
    ["NVIDIA GeForce RTX 3090", "24576", "580.95.05", "8.6", "1", "GPU-cccc"],
]


def _probe(rows, bandwidth=None):
    bw = bandwidth or {}
    return probe_mod._probe_local(
        "rtx-box", "rtx-box", "192.168.0.50", rows=rows,
        peak_bandwidth=lambda index=0: bw.get(index),
    )


def _plan(tp=1, node_ids=("rtx-box",), gpu_ids=None) -> ParallelismPlan:
    return ParallelismPlan(
        kind=ParallelismKind.SINGLE_NODE,
        tensor_parallel=tp,
        pipeline_parallel=1,
        expert_parallel=1,
        data_parallel=1,
        node_ids=list(node_ids),
        reason="test plan",
        measured_link_gbps=0.0,
        rejected=[],
        gpu_ids=gpu_ids,
    )


# --------------------------------------------------------------------------
# probe


def test_each_card_is_its_own_device_with_its_own_memory_and_bandwidth():
    p = _probe(TWO_5090, {0: 1792.1, 1: 1792.1})
    assert [g.index for g in p.gpus] == [0, 1]
    assert [g.uuid for g in p.gpus] == ["GPU-aaaa", "GPU-bbbb"]
    assert all(g.total_memory == 32607 * MIB for g in p.gpus)
    assert p.gpu_count == 2
    assert p.total_memory == 2 * 32607 * MIB
    assert p.addressable_memory == sum(g.addressable_memory for g in p.gpus)
    assert p.memory_bandwidth_gbps == 1792.1


def test_mixed_cards_are_described_as_they_are_not_as_copies_of_gpu_0():
    p = _probe(MIXED, {0: 1792.1, 1: 936.2})
    assert [g.name for g in p.gpus] == ["NVIDIA GeForce RTX 5090", "NVIDIA GeForce RTX 3090"]
    assert p.gpus[1].total_memory == 24576 * MIB
    assert p.total_memory == (32607 + 24576) * MIB  # not 2 x 32607
    # Every rank decodes in step, so the slowest card is the node's figure.
    assert p.memory_bandwidth_gbps == 936.2
    # And a rank's budget is the smaller card's.
    assert p.rank_memory(1.0) == p.gpus[1].addressable_memory


def test_one_card_that_will_not_report_bandwidth_makes_the_node_unknown(caplog):
    p = _probe(TWO_5090, {0: 1792.1})
    assert p.gpus[0].memory_bandwidth_gbps == 1792.1
    assert p.gpus[1].memory_bandwidth_gbps == 0.0
    assert p.memory_bandwidth_gbps == 0.0
    assert "GPU 1" in caplog.text


def test_a_row_without_index_takes_its_position():
    rows = [r[:4] for r in TWO_5090]  # the fallback query has no index column
    p = _probe(rows)
    assert [g.index for g in p.gpus] == [0, 1]
    assert [g.uuid for g in p.gpus] == ["", ""]


def test_gb10_is_one_device_with_the_gb10_figures():
    p = _probe([["NVIDIA GB10", "[N/A]", "580.95.05", "12.1", "0", "GPU-gb10"]])
    assert p.device_class is DeviceClass.GB10
    assert len(p.gpus) == 1 and p.gpus[0].memory_bandwidth_gbps == p.memory_bandwidth_gbps
    assert p.gpus[0].addressable_memory == p.addressable_memory
    assert p.rank_memory() == p.usable_memory()


# --------------------------------------------------------------------------
# the wire


def test_the_per_gpu_list_survives_the_wire():
    p = _probe(MIXED, {0: 1792.1, 1: 936.2})
    assert profile_from_dict(profile_to_dict(p)).gpus == p.gpus


def test_an_older_peer_sends_no_gpus_and_none_are_invented():
    data = profile_to_dict(_probe(TWO_5090))
    data.pop("gpus")
    back = profile_from_dict(data)
    assert back.gpus == ()
    assert back.gpu_count == 2  # the aggregate still stands


@pytest.mark.parametrize(
    "raw",
    [
        "nope",
        [{"name": "no index"}],
        [{"index": 0}, {"index": 0}],  # duplicate index would merge two cards
        [{"index": "x"}],
    ],
)
def test_a_malformed_gpu_list_is_empty_never_partial(raw):
    assert gpus_from_list(raw) == ()


def test_the_per_gpu_used_list_rides_the_agent_payload_and_not_the_history():
    from backend.cluster.registry.serde import telemetry_to_dict

    s = TelemetrySample(1.0, 3 * GIB, 64 * GIB, 0.0, 0.0, 0.0, memory_used_per_gpu=(1 * GIB, 2 * GIB))
    assert telemetry_to_dict("rtx-box", s)["memory_used_per_gpu"] == [1 * GIB, 2 * GIB]
    # as_dict is also every chart's history sample; the ring and the archive
    # must keep one shape (test_history_api).
    assert "memory_used_per_gpu" not in s.as_dict()


def test_the_coordinator_rebuilds_the_per_gpu_list_from_a_peer():
    from backend.cluster.registry.serde import telemetry_from_dict

    def used(raw):
        return telemetry_from_dict(
            {"memory_used_per_gpu": raw}, clock=lambda: 1.0,
        ).memory_used_per_gpu

    assert used([1, 2]) == (1, 2)
    assert used(None) == ()  # an older agent sends nothing
    assert used([1, "x"]) == ()  # never a partial list


# --------------------------------------------------------------------------
# live headroom per card


def _sample(rows):
    profile = _probe(TWO_5090)
    return profile, asyncio.run(read_telemetry(profile, now=1.0, rows=rows))


def test_telemetry_keeps_each_cards_used_memory_and_still_sums():
    profile, s = _sample([["20000", "32607", "100", "50", "90"], ["1000", "32607", "30", "40", "0"]])
    assert s.memory_used_per_gpu == (20000 * MIB, 1000 * MIB)
    assert s.memory_used == 21000 * MIB


def test_one_unreadable_card_leaves_no_per_card_figures():
    profile, s = _sample([["20000", "32607", "100", "50", "90"], ["[N/A]", "32607", "30", "40", "0"]])
    assert s.memory_used_per_gpu == ()


def test_a_rank_gets_the_fullest_selected_cards_headroom_not_the_sum():
    profile, s = _sample([["20000", "32607", "100", "50", "90"], ["1000", "32607", "30", "40", "0"]])
    each = gpu_allocatable_bytes(profile, s, guardrail=0.9)
    assert each[0] < each[1]
    assert rank_allocatable_bytes_or_none(profile, s, 0.9) == each[0]
    # Choose only the idle card and the full one stops binding.
    assert rank_allocatable_bytes_or_none(profile, s, 0.9, gpu_ids=(1,)) == each[1]


def test_with_no_per_card_list_a_rank_is_capped_at_one_card_and_the_nodes_headroom():
    profile = _probe(TWO_5090)
    s = TelemetrySample(1.0, 21000 * MIB, 64 * GIB, 0.0, 0.0, 0.0)  # no per-card list
    assert gpu_allocatable_bytes(profile, s) is None
    assert rank_allocatable_bytes_or_none(profile, s) <= profile.rank_memory()


# --------------------------------------------------------------------------
# the gate


def _check(nodes, plan, weight_bytes, allocatable=None):
    return FitCalculator().check(
        FitRequest(
            shape=QWEN3_30B_A3B,
            context_length=4096,
            max_concurrent_seqs=1,
            kv_dtype="fp16",
            plan=plan,
            weight_bytes=weight_bytes,
        ),
        nodes,
        allocatable=allocatable,
    )


def test_a_rank_larger_than_one_card_is_refused_on_a_two_card_box():
    """The bug: 40 GiB on one rank fits the node's ~56 GiB sum and no card."""
    box = _probe(TWO_5090, {0: 1792.1, 1: 1792.1})
    assert box.usable_memory() > 40 * GIB > box.rank_memory()
    result = _check([box], _plan(tp=1), 40 * GIB)
    assert result.verdict is Verdict.WONT_FIT
    assert "one NVIDIA GeForce RTX 5090 of 2" in result.reason


def test_split_across_both_cards_the_same_load_fits():
    box = _probe(TWO_5090, {0: 1792.1, 1: 1792.1})
    result = _check([box], _plan(tp=2), 40 * GIB)
    assert result.verdict is not Verdict.WONT_FIT, result.reason
    assert result.usable_per_node == box.rank_memory(FitCalculator().guardrail)


def test_an_older_agents_two_card_node_is_budgeted_per_card_and_says_so():
    box = dataclasses.replace(_probe(TWO_5090), gpus=())
    assert box.rank_memory(1.0) == box.addressable_memory // 2
    result = _check([box], _plan(tp=2), 20 * GIB)
    assert any("predates per-GPU reports" in w for w in result.warnings)


def test_a_one_gpu_node_is_budgeted_exactly_as_before():
    assert SPARK_01.rank_memory() == SPARK_01.usable_memory()


# --------------------------------------------------------------------------
# the selection


def test_parse_takes_a_map_of_node_to_indexes():
    assert internal_api._parse_gpu_ids({}) is None
    assert internal_api._parse_gpu_ids({"gpu_ids": {"rtx-box": [1, 0]}}) == {"rtx-box": (0, 1)}


@pytest.mark.parametrize(
    "raw, says",
    [
        ({"rtx-box": []}, "no GPUs"),
        ({"rtx-box": [0, 0]}, "more than once"),
        ({"rtx-box": [True]}, "list of GPU indexes"),
        ({"rtx-box": ["0"]}, "list of GPU indexes"),
        ([0], "must map"),
    ],
)
def test_parse_refuses_a_malformed_selection(raw, says):
    with pytest.raises(ValueError, match=says):
        internal_api._parse_gpu_ids({"gpu_ids": raw})


def test_choosing_one_card_narrows_the_node_the_planner_sees():
    box = _probe(MIXED, {0: 1792.1, 1: 936.2})
    nodes, chosen = internal_api._restrict_to_gpus([box], {"rtx-box": (0,)}, ["rtx-box"], "vllm")
    narrowed = nodes[0]
    assert chosen == (0,)
    assert narrowed.gpu_count == 1
    assert [g.index for g in narrowed.gpus] == [0]
    assert narrowed.total_memory == 32607 * MIB
    assert narrowed.memory_bandwidth_gbps == 1792.1  # the 3090 no longer binds


def test_choosing_every_card_renders_nothing():
    box = _probe(TWO_5090)
    nodes, chosen = internal_api._restrict_to_gpus([box], {"rtx-box": (0, 1)}, ["rtx-box"], "vllm")
    assert chosen is None and nodes[0] == box


@pytest.mark.parametrize(
    "selection, named, runtime, says",
    [
        ({"rtx-box": (2,)}, ["rtx-box"], "vllm", "has no GPU 2"),
        ({"rtx-box": (0,)}, None, "vllm", "needs the machines named"),
        ({"other": (0,)}, ["rtx-box"], "vllm", "which node_ids does not"),
        ({"rtx-box": (0,), "box-b": (1,)}, ["rtx-box", "box-b"], "vllm", "same GPU numbers"),
        ({"rtx-box": (0,)}, ["rtx-box"], "llamacpp", "host memory"),
    ],
)
def test_a_selection_the_launch_cannot_honour_is_refused_by_name(selection, named, runtime, says):
    boxes = [_probe(TWO_5090), dataclasses.replace(_probe(TWO_5090), node_id="box-b")]
    with pytest.raises(ValueError, match=says):
        internal_api._restrict_to_gpus(boxes, selection, named, runtime)


def test_a_node_from_an_older_agent_cannot_have_cards_chosen():
    box = dataclasses.replace(_probe(TWO_5090), gpus=())
    with pytest.raises(ValueError, match="predates per-GPU reports"):
        internal_api._restrict_to_gpus([box], {"rtx-box": (0,)}, ["rtx-box"], "vllm")


# --------------------------------------------------------------------------
# the launch


def test_the_rendered_start_hands_docker_the_chosen_devices():
    from pathlib import Path

    from backend.models.Drate_infrince.command import render
    from backend.models.Drate_infrince.container import create_args
    from tests.unit.fakes import launch_ctx

    def docker_args(plan):
        start = render(launch_ctx(shape=QWEN3_30B_A3B, plan=plan, max_concurrent_seqs=1, served_name="q"), 0)
        return create_args(start, hf_cache_root=Path("/cache"), uid_gid=(1000, 1000), infiniband=False)

    picked = docker_args(_plan(tp=2, gpu_ids=(0, 2)))
    assert picked[picked.index("--gpus") + 1] == '"device=0,2"'
    every = docker_args(_plan(tp=2))
    assert every[every.index("--gpus") + 1] == "all"


def test_a_plan_record_keeps_its_selection_and_an_old_record_has_none():
    plan = _plan(gpu_ids=(1,))
    raw = dataclasses.asdict(plan)
    raw["kind"] = plan.kind.value
    assert ParallelismPlan(**{**raw, "kind": ParallelismKind(raw["kind"])}).gpu_ids == (1,)
    raw.pop("gpu_ids")
    assert ParallelismPlan(**{**raw, "kind": ParallelismKind(raw["kind"])}).gpu_ids is None


# --------------------------------------------------------------------------
# review round: each finding pinned


def test_an_unread_multi_card_node_is_bounded_by_its_live_headroom():
    """An older agent sends no per-card list. Its cards were budgeted at the
    static ceiling, which approved a load the node's own live reading refuses;
    no card has more free than the whole machine, so that bounds the rank."""
    profile = dataclasses.replace(_probe(TWO_5090), gpus=())
    busy = TelemetrySample(1.0, 40 * GIB, 64 * GIB, 0.0, 0.0, 0.0)
    live = rank_allocatable_bytes_or_none(profile, busy, 0.9)
    assert live is not None and live < profile.rank_memory(0.9)
    idle = TelemetrySample(1.0, 0, 64 * GIB, 0.0, 0.0, 0.0)
    assert rank_allocatable_bytes_or_none(profile, idle, 0.9) == profile.rank_memory(0.9)


def test_a_two_card_box_holds_on_one_machine_what_needs_two_ranks():
    from backend.models.fit.calculator import min_nodes_required, ranks_per_node

    box = _probe(TWO_5090, {0: 1792.1, 1: 1792.1})
    assert ranks_per_node(box) == 2 and ranks_per_node(SPARK_01) == 1
    # Sized so one card cannot hold it and two can.
    n = min_nodes_required(QWEN3_30B_A3B, box, 4096, 1, "fp16", weight_bytes=40 * GIB)
    assert n == 1
    assert min_nodes_required(QWEN3_30B_A3B, dataclasses.replace(box, gpu_count=1, gpus=box.gpus[:1]), 4096, 1, "fp16", weight_bytes=40 * GIB) == 2


def test_a_machine_left_out_of_the_selection_is_refused_by_name():
    boxes = [_probe(TWO_5090), dataclasses.replace(_probe(TWO_5090), node_id="box-b")]
    with pytest.raises(ValueError, match="does not name box-b"):
        internal_api._restrict_to_gpus(boxes, {"rtx-box": (1,)}, ["rtx-box", "box-b"], "vllm")
    nodes, chosen = internal_api._restrict_to_gpus(
        boxes, {"rtx-box": (1,), "box-b": (1,)}, ["rtx-box", "box-b"], "vllm"
    )
    assert chosen == (1,) and all(n.gpu_count == 1 for n in nodes)


def test_a_narrowed_mixed_box_is_named_after_the_card_that_runs():
    box = _probe(MIXED, {0: 1792.1, 1: 936.2})
    nodes, _ = internal_api._restrict_to_gpus([box], {"rtx-box": (1,)}, ["rtx-box"], "vllm")
    assert nodes[0].gpu_name == "NVIDIA GeForce RTX 3090"


def test_a_negative_index_from_a_peer_empties_the_list():
    assert gpus_from_list([{"index": -1, "name": "x"}]) == ()


def test_a_relaunch_keeps_the_cards_it_ran_on():
    from backend.models.deploy.relaunch import launch_request_from
    from backend.serving.gateway.profiles_store import REQUEST_KEYS
    from tests.unit.test_relaunch import _deployment

    dep = _deployment()
    dep = dataclasses.replace(dep, plan=dataclasses.replace(dep.plan, gpu_ids=(1,)))
    body = launch_request_from(dep)
    assert body["gpu_ids"] == {"spark-01": [1], "spark-02": [1]}
    assert set(body) <= REQUEST_KEYS  # a saved profile accepts it
    assert "gpu_ids" not in launch_request_from(_deployment())


def test_the_runtime_flag_is_a_share_of_one_card_not_of_the_sum():
    """vLLM and sglang read the flag per device; the node's figures are the sum."""
    from types import SimpleNamespace

    from backend.models.deploy.manager import DeploymentManager

    box = _probe(TWO_5090, {0: 1792.1, 1: 1792.1})
    card = box.gpus[0].total_memory
    state = SimpleNamespace(profile=box, memory_total=2 * card, memory_used=0)
    registry = SimpleNamespace(
        get_node=lambda _id: state,
        rank_allocatable_or_none=lambda _id, _g=None: int(card * 0.9),
        allocatable_or_none=lambda _id: int(2 * card * 0.9),
    )
    mgr = DeploymentManager.__new__(DeploymentManager)
    mgr.registry = registry
    need = 10 * GIB
    record = SimpleNamespace(deployment=SimpleNamespace(
        plan=_plan(tp=2), runtime="vllm",
        fit=SimpleNamespace(breakdown=SimpleNamespace(total=need)),
    ))
    share = mgr._launch_utilization(record)
    assert share is not None and share >= need / card  # asked of one card
    assert DeploymentManager._one_device(SimpleNamespace(profile=SPARK_01, memory_total=1), None) is None
