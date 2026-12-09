"""The gate, the derivations and admission must price memory the same way.

Four places disagreed with the fit gate about what a byte costs, each in the
direction that wastes memory or names a number the gate then refuses:

* admission charged an fp8 deployment at the settings default (fp16), so it
  admitted half of what the cache it was sized with holds;
* admission divided the KV cost by ``tp * pp`` where the gate divides by
  ``fit.kv.kv_divisor`` -- capped at the KV head count, and 1 for MLA;
* the concurrency search, and both derivations a request with no context or
  no concurrency is given, left out the draft head, the activation chunk and
  the replicated extras the verdict then charged;
* the multimodal processor cache was charged against VRAM on discrete cards,
  where vLLM keeps it in host RAM.
"""

from __future__ import annotations

import dataclasses

from backend.contracts import SpeculativeMethod, SpeculativeSpec
from backend.models.fit.calculator import FitCalculator
from backend.models.fit.capacity import (
    MIN_USEFUL_CONTEXT,
    KvDtypeChoice,
    concurrency_for,
    context_for,
    fp8_kv_native,
    kv_dtype_for,
)
from backend.models.fit.kv import kv_divisor
from backend.models.fit.capacity import mm_cache_charge
from tests.fixtures import (
    DEEPSEEK_V3,
    GIB,
    LLAMA_3_3_70B,
    QWEN3_30B_A3B,
    SPARK_01,
    WS_3090,
)
from tests.unit.test_fit import make_plan
from tests.unit.test_gateway import make_deployment, make_router

BODY = {
    "messages": [{"role": "user", "content": "hello " * 200}],
    "max_tokens": 256,
}


def _charged(deployment) -> int:
    _, _, admission = make_router()
    decision = admission.check(deployment, BODY)
    assert decision.ok, decision.message
    return decision.kv_bytes


class TestAdmissionChargesTheWidthTheCacheWasSizedAt:
    def test_an_fp8_deployment_is_charged_half_of_an_fp16_one(self):
        fp16 = make_deployment("d-16", "m", backend_url="http://x/v1", kv_dtype="fp16")
        fp8 = make_deployment("d-8", "m", backend_url="http://x/v1", kv_dtype="fp8")
        assert _charged(fp8) * 2 == _charged(fp16)

    def test_a_record_with_no_width_is_charged_at_the_settings_default(self):
        """``None`` is "the model's own", which the default stands for."""
        unnamed = make_deployment("d-0", "m", backend_url="http://x/v1", kv_dtype=None)
        fp16 = make_deployment("d-16", "m", backend_url="http://x/v1", kv_dtype="fp16")
        assert _charged(unnamed) == _charged(fp16)


class TestAdmissionDividesLikeTheGate:
    def _with_plan(self, shape_key, plan):
        dep = make_deployment(
            "d-a", "m", backend_url="http://x/v1", shape_key=shape_key
        )
        return dataclasses.replace(dep, plan=plan)

    def test_tp_past_the_kv_head_count_replicates_rather_than_splits(self):
        plan = make_plan(tp=16, node_ids=("spark-01",))
        dep = self._with_plan("llama-3.3-70b", plan)
        _, _, admission = make_router()
        assert LLAMA_3_3_70B.num_kv_heads < 16
        assert admission.kv_divisor(dep) == kv_divisor(LLAMA_3_3_70B, plan)
        assert admission.kv_divisor(dep) == LLAMA_3_3_70B.num_kv_heads

    def test_an_mla_latent_is_held_whole_by_every_tp_rank(self):
        plan = make_plan(tp=2, node_ids=("spark-01",))
        dep = self._with_plan("deepseek-v3", plan)
        _, _, admission = make_router()
        assert admission.kv_divisor(dep) == kv_divisor(DEEPSEEK_V3, plan) == 1.0


SPEC = SpeculativeSpec(SpeculativeMethod.MTP, 4, 3_000_000_000, 1_500_000_000)


class TestTheConcurrencySearchChargesWhatTheVerdictCharges:
    def test_a_draft_head_lowers_the_concurrency_that_fits(self):
        fit, plan = FitCalculator(), make_plan()
        plain = fit.max_seqs(QWEN3_30B_A3B, plan, [SPARK_01], 32768, "fp16", 4096)
        drafted = fit.max_seqs(
            QWEN3_30B_A3B, plan, [SPARK_01], 32768, "fp16", 4096, speculative=SPEC
        )
        assert 1 <= drafted < plain

    def test_the_derived_concurrency_passes_the_gate_it_is_judged_by(self):
        """The bug this pins: a concurrency solved without the extras was a
        number the verdict -- which charges them -- refused."""
        fit, plan = FitCalculator(), make_plan()
        extra = 8 * GIB
        seqs = concurrency_for(
            fit, QWEN3_30B_A3B, plan, [SPARK_01], kv_dtype="fp16",
            context=32768, ceiling=4096, speculative=SPEC,
            chunk_tokens=8192, extra_replicated_bytes=extra,
        )
        assert fit._fits_at(
            QWEN3_30B_A3B, plan, 32768, seqs, "fp16",
            fit._budget([SPARK_01], None)[1], None, SPEC,
            chunk_tokens=8192, extra_replicated_bytes=extra,
        )
        assert not fit._fits_at(
            QWEN3_30B_A3B, plan, 32768, seqs + 1, "fp16",
            fit._budget([SPARK_01], None)[1], None, SPEC,
            chunk_tokens=8192, extra_replicated_bytes=extra,
        )

    def test_the_derived_context_shrinks_for_replicated_extras(self):
        fit, plan = FitCalculator(), make_plan()
        bare = context_for(
            fit, QWEN3_30B_A3B, plan, [SPARK_01], max_seqs=16, kv_dtype="fp16",
        )
        burdened = context_for(
            fit, QWEN3_30B_A3B, plan, [SPARK_01], max_seqs=16, kv_dtype="fp16",
            extra_replicated_bytes=40 * GIB,
        )
        assert burdened < bare


def _choose(nodes=(SPARK_01,), **kw):
    kw.setdefault("kv_dtype", "fp16")
    kw.setdefault("narrow_servable", True)
    kw.setdefault("context", None)
    kw.setdefault("max_seqs", None)
    return kv_dtype_for(FitCalculator(), QWEN3_30B_A3B, make_plan(), list(nodes), **kw)


def _wide_and_narrow(seqs):
    fit = FitCalculator()
    wide = fit.max_context(QWEN3_30B_A3B, make_plan(), [SPARK_01], seqs, "fp16")
    narrow = fit.max_context(QWEN3_30B_A3B, make_plan(), [SPARK_01], seqs, "fp8")
    return wide, narrow


def _crowded_seqs():
    """One sequence more than fits at MIN_USEFUL_CONTEXT at full width."""
    fit = FitCalculator()
    return fit.max_seqs(
        QWEN3_30B_A3B, make_plan(), [SPARK_01], MIN_USEFUL_CONTEXT, "fp16", 100_000
    ) + 1


class TestFp8KvOnlyWhenTheFullWidthCacheLeavesNothingWorthHaving:
    def test_a_roomy_cache_keeps_its_width(self):
        choice = _choose(max_seqs=1)
        assert choice == KvDtypeChoice("fp16")

    def test_crowded_past_the_useful_minimum_narrows_and_says_so(self):
        seqs = _crowded_seqs()
        wide, narrow = _wide_and_narrow(seqs)
        assert wide < MIN_USEFUL_CONTEXT < narrow
        choice = _choose(max_seqs=seqs)
        assert choice.kv_dtype == "fp8"
        assert f"{wide:,}" in choice.said and f"{narrow:,}" in choice.said
        assert "kv_dtype" in choice.said, "the sentence names the way back"

    def test_an_asked_for_context_only_fp8_holds_narrows(self):
        wide, narrow = _wide_and_narrow(16)
        between = (wide + narrow) // 2
        choice = _choose(max_seqs=16, context=between)
        assert choice.kv_dtype == "fp8"
        assert f"{between:,}" in choice.said

    def test_an_asked_for_context_the_full_width_holds_keeps_it(self):
        wide, _ = _wide_and_narrow(16)
        assert _choose(max_seqs=16, context=wide).kv_dtype == "fp16"

    def test_an_asked_for_context_neither_holds_keeps_it_for_the_gate_to_refuse(self):
        _, narrow = _wide_and_narrow(16)
        assert _choose(max_seqs=16, context=narrow * 2).kv_dtype == "fp16"

    def test_an_engine_that_cannot_be_told_the_width_never_gets_one(self):
        assert _choose(max_seqs=_crowded_seqs(), narrow_servable=False).kv_dtype == "fp16"

    def test_a_card_without_native_fp8_is_not_narrowed_on_its_behalf(self):
        """A 3090 is 8.6; native FP8 starts at 8.9 (QUANT_INFO)."""
        assert not fp8_kv_native([WS_3090])
        assert fp8_kv_native([SPARK_01])
        assert not fp8_kv_native([SPARK_01, WS_3090])
        assert not fp8_kv_native([dataclasses.replace(SPARK_01, compute_capability=None)])

    def test_an_already_narrow_width_is_left_alone(self):
        assert _choose(max_seqs=_crowded_seqs(), kv_dtype="fp8") == KvDtypeChoice("fp8")


class TestTheMultimodalCacheCostsHostMemory:
    def test_a_discrete_only_placement_is_not_charged_and_says_why(self):
        charged, said = mm_cache_charge(4.0, [WS_3090])
        assert charged == 0 and said and "host RAM" in said

    def test_unified_memory_is_charged_because_host_memory_is_the_pool(self):
        assert mm_cache_charge(4.0, [SPARK_01]) == (4 * GIB, None)

    def test_a_mix_is_charged(self):
        assert mm_cache_charge(2.0, [WS_3090, SPARK_01]) == (2 * GIB, None)

    def test_unset_charges_nothing(self):
        assert mm_cache_charge(None, [SPARK_01]) == (0, None)
