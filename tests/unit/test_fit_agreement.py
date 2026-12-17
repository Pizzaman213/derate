"""Two answers to one question must agree.

Every bug the Qwen4/RTX 5090 review found was one part of derate answering
a question that another part also answers, differently: the context search
against the gate, the node-count hint against the gate. Each part had tests
of its own and they all passed. These tests ask both and compare, over every
kind of machine derate has a fixture for, so a charge added to one path and
not the other fails here instead of on somebody's card.
"""

import re
from dataclasses import replace

import pytest

from backend.contracts import (
    FitRequest, ParallelismPlan, SpeculativeMethod, SpeculativeSpec, Verdict, guardrail_for,
)
from backend.models.fit import FitCalculator, min_nodes_required
from backend.models.fit.calculator import CONTEXT_ROUNDING, MAX_CONTEXT_SEARCH
from backend.models.Drate_infrince.engines.sglang import OutsidePool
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


def _check(node, tp, shape, weights, context, seqs=1, **charges):
    req = FitRequest(shape=shape, context_length=context, max_concurrent_seqs=seqs,
                     kv_dtype="fp8", plan=_plan(node, tp), weight_bytes=weights, **charges)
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


# -- every charge the gate takes, the searches take ------------------------------

#: One of each charge a request carries beyond the shape. The searches used
#: to list the charges by hand and each list dropped a different one: the
#: concurrency search priced no draft head or processor cache, the context
#: search no processor cache or prefill chunk -- so "reduce concurrency to 4"
#: was refused at 4, and a derived context was refused by its own check.
CHARGES = {
    "draft-head": {"speculative": SpeculativeSpec(SpeculativeMethod.EAGLE3, 4, 2 * GIB, 10**9)},
    "processor-cache": {"extra_replicated_bytes": 2 * GIB},
    "prefill-chunk": {"chunk_tokens": 16384},
    "outside-pool": OutsidePool(2 * GIB, 12 * 1024).kwargs(),
    # Big enough that on a Spark the load, not serving, is what decides for
    # the 70B and Qwen4, and small enough that the 30B still turns on its KV.
    "load-file": {"load_file_bytes": 62 * GIB},
}

CHARGED = [
    pytest.param(*case.values, charges, id=f"{case.id}-{name}")
    for case in CASES
    for name, charges in CHARGES.items()
]


@pytest.mark.parametrize("node, tp, shape, weights, charges", CHARGED)
def test_the_context_search_takes_every_charge_the_gate_takes(node, tp, shape, weights, charges):
    best = FitCalculator().max_context(shape, _plan(node, tp), [node], 1, "fp8", weights, **charges)
    if best:
        assert _fits(_check(node, tp, shape, weights, best, **charges))
    if best < MAX_CONTEXT_SEARCH:
        assert not _fits(_check(node, tp, shape, weights, best + CONTEXT_ROUNDING, **charges))


@pytest.mark.parametrize("node, tp, shape, weights, charges", CHARGED)
def test_the_concurrency_search_takes_every_charge_the_gate_takes(node, tp, shape, weights, charges):
    ceiling, context = 64, 8192
    seqs = FitCalculator().max_seqs(shape, _plan(node, tp), [node], context, "fp8", ceiling,
                                    weights, **charges)
    if seqs:
        assert _fits(_check(node, tp, shape, weights, context, seqs, **charges))
    if seqs < ceiling:
        assert not _fits(_check(node, tp, shape, weights, context, seqs + 1, **charges))


def _offered_concurrency(node, tp, shape, weights, charges) -> int | None:
    refused = _check(node, tp, shape, weights, 32768, 64, **charges)
    offered = re.search(r"reduce concurrency to (\d+) sequences", refused.reason or "")
    return None if _fits(refused) or offered is None else int(offered.group(1))


@pytest.mark.parametrize("node, tp, shape, weights, charges", CHARGED)
def test_a_refusal_that_says_reduce_concurrency_fits_at_that_concurrency(node, tp, shape, weights, charges):
    """The gate's own advice is a third answer to the same question."""
    offered = _offered_concurrency(node, tp, shape, weights, charges)
    if offered is None:
        pytest.skip("the gate does not offer a concurrency here")
    assert _fits(_check(node, tp, shape, weights, 32768, offered, **charges))


def test_the_refusal_cases_are_not_all_skipped():
    """A case with no advice is skipped above; a gate that stopped offering
    any would leave that test green and empty."""
    offered = [c for c in CHARGED if _offered_concurrency(*c.values) is not None]
    assert len(offered) >= len(CHARGED) // 4
    assert {name for c in offered for name, ch in CHARGES.items() if c.values[4] is ch} == set(CHARGES)


@pytest.mark.parametrize("node, tp, shape, weights, charges",
                         [c for c in CHARGED if c.values[1] == 1])
def test_the_node_count_takes_every_charge_the_gate_takes(node, tp, shape, weights, charges):
    needed = min_nodes_required(shape, node, 8192, 1, "fp8", None, weights, **charges)
    assert (needed == 1) == _fits(_check(node, tp, shape, weights, 8192, **charges))


def test_sglang_is_charged_whenever_the_plan_has_a_discrete_card():
    """One rank on one card of a two-card box with nothing ticked, and a plan
    mixing a GB10 with a 5090, were both charged nothing while the launch
    either took 98% of the card or capped a pool nobody had approved."""
    from backend.models.Drate_infrince.engines.sglang import outside_pool
    for nodes in ([fx.RTX_5090], [fx.TWO_5090], [fx.SPARK_01, fx.RTX_5090], [fx.WS_3090]):
        assert any(outside_pool("sglang", nodes)), nodes
    assert not any(outside_pool("sglang", [fx.SPARK_01, fx.SPARK_02]))
    assert not any(outside_pool("vllm", [fx.RTX_5090]))


# -- what the gate approved is what the engine is handed ---------------------

#: (machine, the GPUs ticked on it, tensor parallel). A two-card box three
#: ways: one card ticked, nothing ticked at one rank, and both cards.
LAUNCH_HARDWARE = [(fx.SPARK_01, None, 1), (fx.WS_3090, None, 1), (fx.RTX_5090, None, 1),
                   (fx.TWO_5090, (0,), 1), (fx.TWO_5090, None, 1), (fx.TWO_5090, None, 2)]


def _card(node, attr: str) -> int:
    """One card's figure: the smallest the node has, or the node's own."""
    return min((getattr(g, attr) for g in node.gpus), default=getattr(node, attr))


def _launch(node, gpu_ids, tp, runtime, shape, weights, context):
    """The plan the gate approves for *runtime* on an idle *node* (narrowed as
    the gateway narrows it), the manager that would launch it on the
    registry's whole node, and the node the gate saw; None when the gate
    refuses."""
    from types import SimpleNamespace

    from backend.models.deploy.manager import DeploymentManager
    from backend.models.Drate_infrince.engines.sglang import outside_pool
    from backend.serving.gateway.internal_api import _restrict_to_gpus

    gate_node = node
    if gpu_ids is not None:
        gate_node = _restrict_to_gpus([node], {node.node_id: gpu_ids}, [node.node_id], runtime)[0][0]
    plan = replace(_plan(node, tp), gpu_ids=gpu_ids)
    outside = outside_pool(runtime, [gate_node]).kwargs()
    if context is None:  # the tightest plan: the largest context the gate allows
        context = FitCalculator().max_context(shape, plan, [gate_node], 1, "fp8", weights, **outside)
        if not context:
            return None
    req = FitRequest(shape=shape, context_length=context, max_concurrent_seqs=1, kv_dtype="fp8",
                     plan=plan, weight_bytes=weights, **outside)
    fit = FitCalculator().check(req, [gate_node])
    if not _fits(fit):
        return None
    # An idle machine: each card holds only the driver's share.
    driver = node.total_memory - node.addressable_memory
    state = SimpleNamespace(profile=node, memory_total=node.total_memory, memory_used=driver)

    def card_headroom(_id, gpu_ids=None, guardrail=None):
        cards = [g for g in node.gpus if gpu_ids is None or g.index in gpu_ids]
        share = guardrail if guardrail is not None else guardrail_for(node)
        return min(int(g.addressable_memory * share) - (g.total_memory - g.addressable_memory)
                   for g in cards)

    manager = DeploymentManager.__new__(DeploymentManager)
    manager.registry = SimpleNamespace(get_node=lambda _id: state,
                                       allocatable_or_none=lambda _id: node.total_memory - driver,
                                       rank_allocatable_or_none=card_headroom)
    deployment = SimpleNamespace(plan=plan, runtime=runtime, context_length=context,
                                 max_concurrent_seqs=1, kv_dtype="fp8", shape=shape, fit=fit)
    return SimpleNamespace(deployment=deployment), manager, fit.breakdown, gate_node


LAUNCH_CASES = [
    pytest.param(node, gpu_ids, tp, *shape[1:], context,
                 id=f"{node.node_id}{'-gpu' + str(gpu_ids[0]) if gpu_ids else ''}-tp{tp}-{shape[0]}-{label}")
    for node, gpu_ids, tp in LAUNCH_HARDWARE
    for shape in SHAPES
    for context, label in ((32768, "32k"), (None, "tightest"))
    # Qwen4's recipe is one rank by design (qwen4_cache refuses TP>1).
    if not (tp > 1 and shape[1].qwen4_cache is not None)
]


@pytest.mark.parametrize("node, gpu_ids, tp, shape, weights, context", LAUNCH_CASES)
def test_sglang_is_handed_a_pool_that_holds_what_the_gate_approved(node, gpu_ids, tp, shape, weights, context):
    """The RTX 5090 bug: the gate passed a plan, the launch capped SGLang's
    pool to leave room outside it, and the pool came out smaller than the
    weights. Charged by the gate, the room outside is already in the plan --
    and on one card of two, the launch has to see one card as the gate did."""
    from backend.contracts import FRAMEWORK_OVERHEAD, is_discrete
    from backend.models.Drate_infrince.engines.sglang import (
        OUTSIDE_POOL_BYTES, OUTSIDE_POOL_BYTES_PER_TOKEN)

    launch = _launch(node, gpu_ids, tp, "sglang", shape, weights, context)
    if launch is None:
        pytest.skip("the gate refuses this plan")
    record, manager, breakdown, gate_node = launch
    share = manager._launch_utilization(record)
    # The measured room, stated here rather than asked of the predicate under
    # test: a predicate that skipped a card would otherwise skip the check.
    outside = OutsidePool(OUTSIDE_POOL_BYTES, OUTSIDE_POOL_BYTES_PER_TOKEN)
    if is_discrete(gate_node):  # a share of the card's raw free memory after the context
        raw_free = _card(gate_node, "addressable_memory") - FRAMEWORK_OVERHEAD
        pool = share * raw_free
        assert pool >= breakdown.total - breakdown.framework_overhead
        assert raw_free - pool >= outside.at(record.deployment.context_length) - 1
    else:  # GB10: the general path, a claim on what is free
        assert share * gate_node.addressable_memory >= breakdown.total


@pytest.mark.parametrize("node, gpu_ids, tp, shape, weights, context",
                         [c for c in LAUNCH_CASES if c.values[5] == 32768])
def test_vllm_is_handed_the_kv_the_gate_approved_and_room_for_the_rest(node, gpu_ids, tp, shape, weights, context):
    launch = _launch(node, gpu_ids, tp, "vllm", shape, weights, context)
    if launch is None:
        pytest.skip("the gate refuses this plan")
    record, manager, breakdown, gate_node = launch
    kv = manager._launch_kv_cache_bytes(record)
    if shape.qwen4_cache is None:
        assert kv == breakdown.kv_cache + manager.KV_CACHE_LAUNCH_MARGIN_BYTES
    else:  # Qwen4's physical allocation is reserved exactly
        assert kv == breakdown.kv_cache
    assert manager._launch_utilization(record) * _card(gate_node, "total_memory") >= breakdown.total


def test_the_launch_cases_are_not_all_refused():
    """A case the gate refuses is skipped above, so a gate that refused
    everything would leave both launch tests green and empty."""
    launched = [c for c in LAUNCH_CASES
                if _launch(*c.values[:3], "sglang", *c.values[3:]) is not None]
    assert len(launched) >= len(LAUNCH_CASES) // 2
    two_cards = {(c.values[1], c.values[2]) for c in launched if c.values[0] is fx.TWO_5090}
    assert two_cards == {((0,), 1), (None, 1), (None, 2)}  # every way of using two cards
