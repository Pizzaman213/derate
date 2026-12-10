"""Two answers to one question must agree.

Every bug the Qwen4/RTX 5090 review found was one part of derate answering
a question that another part also answers, differently: the context search
against the gate, the node-count hint against the gate. Each part had tests
of its own and they all passed. These tests ask both and compare, over every
kind of machine derate has a fixture for, so a charge added to one path and
not the other fails here instead of on somebody's card.
"""

from dataclasses import replace

import pytest

from backend.contracts import FitRequest, ParallelismPlan, Verdict
from backend.models.fit import FitCalculator, min_nodes_required
from backend.models.fit.calculator import CONTEXT_ROUNDING, MAX_CONTEXT_SEARCH
from tests import fixtures as fx
from tests.unit.test_qwen4_cache import TABLES, qwen_resolution

GIB = fx.GIB


def _plan(node, tp=1) -> ParallelismPlan:
    return replace(fx.single_node_plan(node.node_id), tensor_parallel=tp)


#: (machine, its plan's tensor-parallel degree). Spark and 3090 are the
#: shipped fixtures; the 5090s are the discrete cards the review was about.
HARDWARE = [(fx.SPARK_01, 1), (fx.WS_3090, 1), (fx.RTX_5090, 1), (fx.TWO_5090, 2)]

#: (label, shape, measured checkpoint bytes). Qwen4 twice: its n-gram tables
#: are what the search and the node hint priced differently from the gate.
SHAPES = [
    ("dense-70b", fx.LLAMA_3_3_70B, 40 * GIB),
    ("moe-30b", fx.QWEN3_30B_A3B, 17 * GIB),
    ("qwen4", qwen_resolution().shape, 44 * GIB),
    ("qwen4-tables", replace(qwen_resolution().shape, host_table_bytes=TABLES), 44 * GIB),
]

CASES = [
    pytest.param(node, tp, shape, weights, id=f"{node.node_id}-{label}")
    for node, tp in HARDWARE
    for label, shape, weights in SHAPES
    # Qwen4's recipe is one rank by design (qwen4_cache refuses TP>1).
    if not (tp > 1 and shape.qwen4_cache is not None)
]


def _check(node, tp, shape, weights, context, seqs=1):
    req = FitRequest(shape=shape, context_length=context, max_concurrent_seqs=seqs,
                     kv_dtype="fp8", plan=_plan(node, tp), weight_bytes=weights)
    return FitCalculator().check(req, [node])


def _fits(result) -> bool:
    return result.verdict is not Verdict.WONT_FIT


@pytest.mark.parametrize("node, tp, shape, weights", CASES)
def test_max_context_is_the_last_context_the_gate_passes(node, tp, shape, weights):
    best = FitCalculator().max_context(shape, _plan(node, tp), [node], 1, "fp8", weights)
    if best:
        assert _fits(_check(node, tp, shape, weights, best))
    if best < MAX_CONTEXT_SEARCH:
        assert not _fits(_check(node, tp, shape, weights, best + CONTEXT_ROUNDING))
    # ...and the figure the gate reports on its own result is the same one.
    reported = _check(node, tp, shape, weights, CONTEXT_ROUNDING).max_context_that_fits
    assert (reported or 0) == best


@pytest.mark.parametrize("node, tp, shape, weights", CASES)
def test_max_seqs_is_the_last_concurrency_the_gate_passes(node, tp, shape, weights):
    ceiling, context = 64, 8192
    seqs = FitCalculator().max_seqs(shape, _plan(node, tp), [node], context, "fp8", ceiling, weights)
    if seqs:
        assert _fits(_check(node, tp, shape, weights, context, seqs))
    if seqs < ceiling:
        assert not _fits(_check(node, tp, shape, weights, context, seqs + 1))


@pytest.mark.parametrize("node, tp, shape, weights",
                         [c for c in CASES if c.values[1] == 1])
def test_one_node_is_enough_exactly_when_the_gate_passes_one_node(node, tp, shape, weights):
    needed = min_nodes_required(shape, node, 8192, 1, "fp8", None, weights)
    assert (needed == 1) == _fits(_check(node, tp, shape, weights, 8192))
