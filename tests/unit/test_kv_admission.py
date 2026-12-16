"""The request gate and the launch gate price one cache.

The launch gate sizes a deployment's KV pool from what each layer keeps
(`fit/kv.py`); the request gate commits out of that pool. Counted as a flat
rate per token there, an idle RWKV-7 answered 429 to a request its plan had
room for sixteen of, and Nemotron 3 Nano admitted 2 of 16.
"""

from __future__ import annotations

import pytest

from backend.contracts import (
    Deployment, DeploymentState, EngineOptions, FitRequest, SpeculativeMethod, SpeculativeSpec,
)
from backend.models.fit.calculator import FitCalculator, speculative_kv_bytes_per_rank
from backend.models.resolver.speculators import _kv_ratio
from backend.serving.gateway.admission import AdmissionController
from backend.serving.gateway.settings import GatewaySettings
from tests import fixtures as fx
from tests.unit.test_cache_layout import shape_of

CONTEXT = 32768
LAYOUTS = ["rwkv7-g1n-2.9b", "nemotron-3-nano-30b-a3b-nvfp4", "nanbeige4.2-3b", "gemma-4-31b-it",
           "lfm3-1.7b", "olmo-3-7b-instruct", "gpt-oss-20b"]


def deployed(name: str, seqs: int) -> Deployment:
    shape, plan = shape_of(name), fx.single_node_plan(fx.SPARK_01.node_id)
    fit = FitCalculator().check(FitRequest(
        shape=shape, context_length=CONTEXT, max_concurrent_seqs=seqs, kv_dtype="fp16", plan=plan,
    ), [fx.SPARK_01])
    return Deployment(
        deployment_id="d-1", served_name="m", shape=shape, plan=plan, fit=fit, runtime="vllm",
        state=DeploymentState.READY, backend_url="http://x/v1", context_length=CONTEXT,
        max_concurrent_seqs=seqs, started_at=0.0, last_error=None, engine_options=EngineOptions(),
    )


def gate() -> AdmissionController:
    return AdmissionController(
        registry=None, fit=FitCalculator(), deployments=None, settings=GatewaySettings())


def ask(tokens: int, **over) -> dict:
    settings = GatewaySettings()
    return {"prompt": "x" * int((tokens - 600) * settings.chars_per_token), "max_tokens": 256, **over}


@pytest.mark.parametrize("name", LAYOUTS)
def test_as_many_full_requests_are_admitted_as_were_planned(name):
    admission, deployment = gate(), deployed(name, 16)
    admitted = 0
    while admitted < 40:
        decision = admission.check(deployment, ask(CONTEXT))
        if not decision.ok:
            break
        admission.commit("d-1", decision.kv_bytes)
        admitted += 1
    assert 16 <= admitted <= 17, decision.message


@pytest.mark.parametrize("name", LAYOUTS)
def test_an_idle_deployment_takes_a_request_that_fills_its_context(name):
    assert gate().check(deployed(name, 1), ask(CONTEXT)).ok


@pytest.mark.parametrize("name", LAYOUTS)
def test_copies_cost_no_more_than_the_pool(name):
    decision = gate().check(deployed(name, 4), ask(CONTEXT, n=8))
    assert decision.ok, decision.message


def test_a_short_request_costs_a_short_share():
    deployment = deployed("olmo-3-7b-instruct", 16)
    short, full = (gate().check(deployment, ask(n)).kv_bytes for n in (1024, CONTEXT))
    assert 0 < short < full / 4
    # A recurrent state is whole from the first token.
    recurrent = deployed("rwkv7-g1n-2.9b", 16)
    short, full = (gate().check(recurrent, ask(n)).kv_bytes for n in (1024, CONTEXT))
    assert short == full


@pytest.mark.parametrize("name", LAYOUTS + ["nemotron-3-super-120b-nvfp4"])
def test_a_draft_head_is_charged_its_own_cache_whatever_the_target_keeps(name):
    """One full-attention layer is one full-attention layer. Scaled from a
    hybrid target's own cache it was charged a fifth of that, and from
    RWKV-7's 0.4% of it."""
    target = shape_of(name)
    head = shape_of("olmo-3-7b-instruct", num_layers=1, cache_layout=None,
                    sliding_window=None, layers_with_full_attention=None)
    spec = SpeculativeSpec(SpeculativeMethod.EAGLE3, 0, 0, 0, "h", _kv_ratio(head, target))
    charged = speculative_kv_bytes_per_rank(
        target, fx.single_node_plan("n"), 2, "bf16", spec, 16384)
    assert charged == pytest.approx(2 * 16384 * 2 * head.num_kv_heads * head.effective_head_dim * 2)


def test_a_short_request_is_priced_at_the_step_the_pool_was_sized_with():
    """A 96 GiB card reads 8,192 prompt tokens at a time. Priced at 2,048, a
    short request on it looked twice its size and half as many got in."""
    from types import SimpleNamespace

    from tests.unit.test_engine_room import BIG_CARD

    deployment = deployed("gemma-4-31b-it", 8)
    deployment.plan = fx.single_node_plan(BIG_CARD.node_id)
    on = lambda node: AdmissionController(  # noqa: E731
        registry=SimpleNamespace(get_node=lambda _id: SimpleNamespace(profile=node)),
        fit=FitCalculator(), deployments=None, settings=GatewaySettings())
    cost = on(BIG_CARD).check(deployment, ask(1024)).kv_bytes
    assert 0 < cost < on(fx.SPARK_01).check(deployment, ask(1024)).kv_bytes
    deployment.engine_options = EngineOptions(max_num_batched_tokens=2048)
    assert on(BIG_CARD).check(deployment, ask(1024)).kv_bytes > cost
