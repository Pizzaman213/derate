"""The planner's node count is priced on what the fit gate charges.

Qwen3.8-Flash-Next at nvfp4 is ~47 GiB by `total_params * bytes_per_param`
and 124 GiB on disk. Priced by the formula, `min_nodes` came back 1, the plan
stayed on one Spark with a second one ticked beside it, and the fit gate then
refused at 132 GiB per rank saying "it needs 2 nodes". A draft head, the
processor cache and the prefill chunk were left out the same way, so near the
boundary a speculative plan stayed on one node the gate refused.
"""

from __future__ import annotations

import pytest

from backend.contracts import SpeculativeMethod, SpeculativeSpec
from backend.models.fit import calculator
from backend.models.planner import GateCharges, Planner, fit_bridge
from tests.fixtures import GB10_PROFILES, LINK_SPARK_10G, QWEN3_30B_A3B, SPARK_01
from tests.unit.test_planner import FixedFit

SPARKS = list(GB10_PROFILES)
CTX = 8192
DRAFT = SpeculativeSpec(SpeculativeMethod.EAGLE3, 4, 8 * 2**30, 4 * 10**9)


def _edge_weights(count) -> int:
    """The largest measured weight that still fits one node, by bisection."""
    lo, hi = 1, int(SPARK_01.usable_memory() * 2)
    while hi - lo > 2**24:
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if count(mid) == 1 else (lo, mid)
    return lo


def test_measured_weights_too_big_for_one_node_split_across_two():
    """The formula fits one Spark; the measured figure does not."""
    usable = SPARK_01.usable_memory()
    formula = Planner().plan(
        QWEN3_30B_A3B, SPARKS, LINK_SPARK_10G, "throughput", 1, context_length=CTX,
    )
    assert len(formula.node_ids) == 1, "the formula alone fits one Spark"

    measured = Planner().plan(
        QWEN3_30B_A3B, SPARKS, LINK_SPARK_10G, "throughput", 1, context_length=CTX,
        memory=GateCharges(weight_bytes=int(usable * 1.2)),
    )
    assert sorted(measured.node_ids) == ["spark-01", "spark-02"]
    assert measured.tensor_parallel * measured.pipeline_parallel == 2


def test_measured_weights_reach_the_operator_degree_path_too():
    """`plan_for` takes the same figure, so a pinned shape is costed alike."""
    plan = Planner().plan_for(
        QWEN3_30B_A3B, SPARKS, LINK_SPARK_10G, "throughput", 1,
        pipeline_parallel=2, context_length=CTX,
        memory=GateCharges(weight_bytes=int(SPARK_01.usable_memory() * 1.2)),
    )
    assert plan.pipeline_parallel == 2


def test_a_draft_head_at_the_boundary_tips_the_plan_onto_two_nodes():
    """The gate charges the draft; the node count has to as well."""
    count = lambda w: calculator.min_nodes_required(  # noqa: E731
        QWEN3_30B_A3B, SPARK_01, CTX, 1, weight_bytes=w
    )
    edge = _edge_weights(count)
    plain = Planner().plan(
        QWEN3_30B_A3B, SPARKS, LINK_SPARK_10G, "throughput", 1, context_length=CTX,
        memory=GateCharges(weight_bytes=edge),
    )
    drafted = Planner().plan(
        QWEN3_30B_A3B, SPARKS, LINK_SPARK_10G, "throughput", 1, context_length=CTX,
        memory=GateCharges(weight_bytes=edge, speculative=DRAFT),
    )
    assert len(plain.node_ids) == 1
    assert len(drafted.node_ids) == 2


@pytest.mark.parametrize(
    "extra",
    [
        {"speculative": DRAFT},
        {"extra_replicated_bytes": 8 * 2**30},
    ],
)
def test_both_helpers_charge_what_the_gate_charges(extra):
    """The calculator and the planner's fallback each move at the boundary."""
    for helper in (calculator.min_nodes_required, fit_bridge.min_nodes_required):
        edge = _edge_weights(lambda w: helper(QWEN3_30B_A3B, SPARK_01, CTX, 1, weight_bytes=w))
        assert helper(QWEN3_30B_A3B, SPARK_01, CTX, 1, weight_bytes=edge) == 1
        assert helper(QWEN3_30B_A3B, SPARK_01, CTX, 1, weight_bytes=edge, **extra) >= 2


def test_the_refusal_names_the_node_count_the_draft_needs():
    """`_nodes_phrase` ("it needs N nodes") counts the draft too."""
    from backend.contracts import FitRequest

    edge = _edge_weights(
        lambda w: calculator.min_nodes_required(QWEN3_30B_A3B, SPARK_01, CTX, 1, weight_bytes=w)
    )
    req = FitRequest(
        shape=QWEN3_30B_A3B, context_length=CTX, max_concurrent_seqs=1, kv_dtype="fp16",
        plan=None, weight_bytes=edge, speculative=DRAFT,
    )
    assert calculator.FitCalculator()._nodes_phrase(req, SPARK_01) == "2 nodes"


def test_every_charge_is_a_fit_request_field():
    """The node count is offered what the gate charges, by the same names."""
    import dataclasses

    from backend.contracts import FitRequest

    gate = {f.name for f in dataclasses.fields(FitRequest)}
    charges = {f.name for f in dataclasses.fields(GateCharges)}
    assert charges <= gate, charges - gate
    assert set(GateCharges(1, DRAFT, 2, 3, 4, 5).kwargs()) == charges


def test_fallback_fit_prefers_a_measured_figure_above_the_formula():
    """The planner's own fallback honours `weight_bytes` as a floor only."""
    usable = SPARK_01.usable_memory()
    base = fit_bridge.min_nodes_required(QWEN3_30B_A3B, SPARK_01, CTX, 1)
    assert base == 1
    assert fit_bridge.min_nodes_required(
        QWEN3_30B_A3B, SPARK_01, CTX, 1, weight_bytes=int(usable * 1.2)
    ) >= 2
    # Below the formula it changes nothing: a floor may not move down.
    assert fit_bridge.min_nodes_required(
        QWEN3_30B_A3B, SPARK_01, CTX, 1, weight_bytes=1
    ) == base


def test_a_fit_helper_is_handed_only_what_was_measured():
    """Unset facts are not sent, so a helper sees exactly what is known."""
    seen = []

    class Recording(FixedFit):
        def min_nodes_required(self, *a, **kw):
            seen.append(kw)
            return 1

    for memory in (None, GateCharges(weight_bytes=123, speculative=DRAFT)):
        Planner(fit=Recording(1)).plan(
            QWEN3_30B_A3B, SPARKS, LINK_SPARK_10G, "throughput", 1,
            context_length=CTX, memory=memory,
        )
    assert "weight_bytes" not in seen[0]
    assert seen[-1]["weight_bytes"] == 123 and seen[-1]["speculative"] is DRAFT


def test_the_plan_route_hands_the_planner_what_was_measured():
    """`rank_plans` forwards `memory` only to a planner that declares it.

    Probed, never retried: a TypeError retry has to guess which keyword was
    refused, and dropping the wrong ones loses `context_length` and `kv_dtype`.
    """
    from backend.serving.gateway.plans import rank_plans

    seen = {}
    memory = GateCharges(weight_bytes=123)

    class Recording:
        def alternatives(self, *args, **kwargs):
            seen.update(kwargs)
            return ["plan"]

    args = (QWEN3_30B_A3B, SPARKS, None, "throughput", 1)
    opts = dict(context_length=CTX, kv_dtype="fp16", allow_mixed_hardware=False)
    rank_plans(Recording(), *args, **opts, memory=memory)
    assert seen["memory"] is memory

    class Older:
        def alternatives(self, shape, nodes, link, target, concurrency, *,
                         context_length=None, kv_dtype="auto",
                         allow_mixed_hardware=False):
            return [(context_length, kv_dtype)]

    assert rank_plans(Older(), *args, **opts, memory=memory) == [(CTX, "fp16")]

    class PortOnly:
        def plan(self, shape, nodes, link, target, concurrency, *,
                 context_length=None, kv_dtype="auto"):
            return (context_length, kv_dtype)

    assert rank_plans(PortOnly(), *args, **opts, memory=memory) == [(CTX, "fp16")]

    class FrozenFive:
        def plan(self, shape, nodes, link, target, concurrency):
            return "five"

    assert rank_plans(FrozenFive(), *args, **opts, speculative_window=4, memory=memory) == ["five"]

    class Windowed(Older):
        def alternatives(self, *a, speculative_window=1, **kw):
            return [speculative_window]

    assert rank_plans(Windowed(), *args, **opts, speculative_window=4) == [4]
    assert rank_plans(Windowed(), *args, **opts) == [1], "a window of one is not offered"
