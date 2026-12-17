"""The planner sizes on what the fit gate charges, because it asks the gate.

Qwen3.8-Flash-Next at nvfp4 is ~47 GiB by `total_params * bytes_per_param`
and 124 GiB on disk. Priced by the formula, the plan stayed on one Spark and
the gate then refused it. `place()` asks `FitCalculator.check` about every
shape it tries, with the same charges the gate gets, so the measured weights,
a draft head and the processor cache all move the plan the way they move the
verdict.
"""

from __future__ import annotations

import dataclasses

from backend.contracts import FitRequest, HostRoom, SpeculativeMethod, SpeculativeSpec
from backend.models.fit import FitCalculator, GateCharges, calculator
from backend.models.fit.engine_room import engine_bytes
from backend.models.planner import Ask, place
from tests.fixtures import GB10_PROFILES, QWEN3_30B_A3B, SPARK_01

SPARKS = list(GB10_PROFILES)
CTX = 8192
DRAFT = SpeculativeSpec(SpeculativeMethod.EAGLE3, 4, 8 * 2**30, 4 * 10**9)


def _place(charges=GateCharges(), **kw):
    ask = Ask(shape=QWEN3_30B_A3B, nodes=SPARKS, runtime="vllm", kv_dtype="fp16",
              context=CTX, concurrency=1, charges=charges, **kw)
    return place(ask, FitCalculator()).plan


def _edge_weights() -> int:
    """The largest measured weight that still fits one node, by bisection."""
    count = lambda w: calculator.min_nodes_required(  # noqa: E731
        QWEN3_30B_A3B, SPARK_01, CTX, 1, kv_dtype="fp16", weight_bytes=w)
    lo, hi = 1, int(SPARK_01.usable_memory() * 2)
    while hi - lo > 2**24:
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if count(mid) == 1 else (lo, mid)
    return lo


def test_measured_weights_too_big_for_one_node_split_across_two():
    assert len(_place().node_ids) == 1, "the formula alone fits one Spark"
    measured = _place(GateCharges(weight_bytes=int(SPARK_01.usable_memory() * 1.2)))
    assert measured.node_ids == ["spark-01", "spark-02"]
    assert measured.tensor_parallel * measured.pipeline_parallel == 2


def test_a_draft_head_at_the_boundary_tips_the_plan_onto_two_nodes():
    edge = _edge_weights()
    assert len(_place(GateCharges(weight_bytes=edge)).node_ids) == 1
    assert len(_place(GateCharges(weight_bytes=edge, speculative=DRAFT)).node_ids) == 2


def test_the_processor_cache_moves_the_plan_too():
    edge = _edge_weights()
    assert len(_place(GateCharges(weight_bytes=edge, extra_replicated_bytes=8 * 2**30)).node_ids) == 2


def test_the_refusal_names_the_node_count_the_draft_needs():
    """`_nodes_phrase` ("it needs N nodes") counts the draft too."""
    req = FitRequest(
        shape=QWEN3_30B_A3B, context_length=CTX, max_concurrent_seqs=1, kv_dtype="fp16",
        plan=None, weight_bytes=_edge_weights(), speculative=DRAFT,
        outside_pool_bytes=engine_bytes(QWEN3_30B_A3B, SPARK_01),  # as check() hands it on
    )
    assert calculator.FitCalculator()._nodes_phrase(req, SPARK_01) == "2 nodes"


def test_every_charge_is_a_fit_request_field():
    gate = {f.name for f in dataclasses.fields(FitRequest)}
    charges = {f.name for f in dataclasses.fields(GateCharges)}
    assert charges <= gate, charges - gate
    assert set(GateCharges(1, DRAFT, 2, 3, 4, 5, 6, 7, "a launch", 8, "sglang",
                           9, True, 10, (HostRoom("n", 11, 12),), True).kwargs()) == charges
