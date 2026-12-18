"""The size derate serves a model at when nobody named one, and the ones it offers.

On 2026-12-18 every model opened at 4,096 tokens by as many requests as fit:
unusable for an agent, and one that used every free byte, so the launch a
minute later was refused 0.5 GiB over.
"""

from __future__ import annotations

import dataclasses

import pytest

from backend.contracts import DeviceClass, Verdict
from backend.models.fit import GateCharges
from backend.models.fit.calculator import FitCalculator
from backend.models.fit.decode import rate_range
from backend.models.fit.capacity import MAX_DERIVED_CONCURRENCY, MIN_USEFUL_CONTEXT, TARGET_CONTEXT, context_for
from backend.models.fit.sizing import DEFAULT_SHARE, SPARE_BYTES, Size, Sizer
from tests.fixtures import LLAMA_3_3_70B, MODEL_SHAPES, QWEN3_30B_A3B, SPARK_01, SPARK_02
from tests.unit.test_fit import make_plan

GIB = 2**30
WINDOW = 262_144


def sizer(free_gib, shape=QWEN3_30B_A3B, node=SPARK_01, **kw):
    fit = kw.pop("fit", None) or FitCalculator()
    return Sizer(
        fit=fit, shape=shape, plan=make_plan(), nodes=[node], kv_dtype="fp16", runtime=kw.pop("runtime", "vllm"),
        budgets={node.node_id: int(free_gib * GIB)} if free_gib else {},
        native_window=kw.pop("window", WINDOW), charges_on=lambda _context: GateCharges(), **kw,
    )


def judged(s, size, budgets=None):
    return s.fit.check(s.request(size), s.nodes, allocatable=budgets or s.budgets or None)


def smallest_room(s, context):
    """The GiB that hold one request at *context*, and nothing more."""
    total = judged(s, Size(context, 1, GateCharges())).breakdown.total
    return total / GIB


class TestTheDefaultIs64kFirst:
    def test_the_context_reaches_the_target_before_a_second_request_is_added(self):
        s = sizer(100)
        size = s.pick()
        assert size.context >= TARGET_CONTEXT
        assert size.concurrency > 1

    def test_one_more_request_would_not_have_fit_at_the_target(self):
        s = sizer(90)
        size = s.pick()
        assert 1 < size.concurrency < 16
        more = dataclasses.replace(size, context=TARGET_CONTEXT, concurrency=size.concurrency + 1)
        first = judged(s, Size(TARGET_CONTEXT, 1, size.charges)).headroom
        assert judged(s, more).headroom < first * (1 - DEFAULT_SHARE)

    @pytest.mark.parametrize("free", [80, 90, 100])
    def test_at_least_half_of_what_the_first_request_leaves_stays_free(self, free):
        """A 0.6B embedding model opened on 42 of 45.7 GiB, all of it for requests nobody asked for."""
        s = sizer(free)
        size = s.pick()
        first = judged(s, Size(TARGET_CONTEXT, 1, size.charges)).headroom
        assert size.context == TARGET_CONTEXT
        assert judged(s, size).headroom >= first * (1 - DEFAULT_SHARE)

    def test_the_half_is_counted_on_the_gates_own_headroom(self):
        """A load that peaks above what the model then holds: the half was taken of
        the smaller figure, and 16 requests that cost 4 GiB came out as one."""
        s = dataclasses.replace(sizer(90, shape=MODEL_SHAPES["gpt-oss-120b"], window=8192),
                                charges_on=lambda _context: GateCharges(load_file_bytes=15 * GIB))
        assert s.pick().concurrency == MAX_DERIVED_CONCURRENCY

    def test_a_machine_nobody_read_is_counted_at_its_ceiling(self):
        s = dataclasses.replace(sizer(117), nodes=[SPARK_01, SPARK_02],
                                plan=make_plan(tp=2, node_ids=[SPARK_01.node_id, SPARK_02.node_id]))
        size = s.pick(context=100_000)
        first = judged(s, Size(100_000, 1, size.charges)).headroom
        assert judged(s, size).headroom >= first * (1 - DEFAULT_SHARE)

    def test_a_length_nobody_named_does_not_grow_to_fill_the_machine(self):
        s = sizer(100)
        size = s.pick(concurrency=1)
        assert size.context == TARGET_CONTEXT
        assert s.why(None, 1, size, judged(s, size)) == (
            "Requests at once is yours. Length: 64k tokens, the most derate picks by itself.")

    def test_where_the_target_does_not_fit_once_it_is_the_longest_that_does(self):
        s = sizer(smallest_room(sizer(100), 32_768) + 1)
        size = s.pick()
        assert size.concurrency == 1
        assert MIN_USEFUL_CONTEXT < size.context < TARGET_CONTEXT
        assert "64k tokens do not fit" in s.why(None, None, size, judged(s, size))

    def test_a_model_with_a_shorter_window_is_filled_at_its_own(self):
        s = sizer(100, window=32_768)
        size = s.pick()
        assert size.context == 32_768 and size.concurrency > 1
        assert s.why(None, None, size, judged(s, size)) == (
            "Chosen for you: all 32,768 tokens this model can take first, then more requests, "
            "in up to half of the memory left after the first.")

    def test_a_model_that_states_no_window_gets_the_short_context_and_its_requests(self):
        s = sizer(100, window=None)
        size = s.pick()
        assert size.context == 8192 and size.concurrency == 16
        assert "does not say how long a context it takes" in s.why(None, None, size, judged(s, size))

    def test_a_named_number_is_never_changed(self):
        s = sizer(100)
        assert s.pick(context=8192).context == 8192
        assert s.pick(concurrency=3).concurrency == 3
        both = s.pick(context=8192, concurrency=2)
        assert (both.context, both.concurrency) == (8192, 2)

    def test_the_engines_own_number_of_requests_stands(self):
        s = sizer(100, engine_concurrency=1)
        assert s.pick().concurrency == 1


class TestTheSpare:
    def test_a_shared_memory_machine_keeps_one_gib_back(self):
        s = sizer(75)
        assert judged(s, s.pick()).headroom >= SPARE_BYTES

    def test_a_card_with_memory_of_its_own_keeps_nothing_back(self):
        card = dataclasses.replace(SPARK_01, device_class=DeviceClass.DISCRETE)
        s = sizer(75, node=card)
        assert s.held_back == s.budgets

    def test_a_model_that_only_fits_without_the_spare_is_still_served(self):
        s = sizer(smallest_room(sizer(100), 8192) + 0.1)
        size = s.pick()
        assert size.context >= 8192
        assert judged(s, size).verdict is not Verdict.WONT_FIT
        assert s.why(None, None, size, judged(s, size)) == (
            "Chosen for you: 1 request at once, and the length is the longest that fits. "
            "It leaves less than 1 GiB spare.")

    def test_64k_that_only_fits_without_the_spare_is_not_called_too_big(self):
        s = sizer(smallest_room(sizer(100), TARGET_CONTEXT) + 0.2)
        size = s.pick()
        assert MIN_USEFUL_CONTEXT < size.context < TARGET_CONTEXT
        assert judged(s, dataclasses.replace(size, context=TARGET_CONTEXT)).verdict is not Verdict.WONT_FIT
        assert s.why(None, None, size, judged(s, size)) == (
            "Chosen for you: 64k tokens do not fit in the memory here with 1 GiB left spare, "
            "so this is the longest that does, 1 request at a time.")

    def test_a_cpu_machine_keeps_it_back_too(self):
        cpu = dataclasses.replace(SPARK_01, device_class=DeviceClass.CPU)
        s = sizer(75, node=cpu)
        assert s.held_back[cpu.node_id] == s.budgets[cpu.node_id] - SPARE_BYTES

    def test_an_engine_with_measured_sizes_is_not_dropped_to_the_next_one_down(self):
        s = sizer(75, runtime="ds4")
        assert s.held_back == s.budgets

    def test_memory_nobody_measured_is_not_called_full(self):
        s = sizer(None, shape=LLAMA_3_3_70B)
        size = s.pick(None, 64)
        refused = dataclasses.replace(judged(s, size), verdict=Verdict.WONT_FIT)
        assert s.why(None, None, size, refused).startswith("Nothing has measured the free memory here")

    def test_the_gate_itself_still_judges_every_free_byte(self):
        s = sizer(75)
        assert judged(s, s.pick()).usable_per_node == s.budgets[SPARK_01.node_id]


class TestTheSpeedIsSaidAsARange:
    def test_the_verdict_gives_both_ends_and_promises_neither(self):
        s = sizer(100)
        result = judged(s, s.pick(context=8192, concurrency=1))
        low, high = result.predicted_decode_tps, result.predicted_decode_tps_empty
        assert low < high
        assert f"Predicted decode between {low:.0f} and {high:.0f} tok/s per sequence, " in result.reason
        assert "falling to" not in result.reason

    @pytest.mark.parametrize("full, empty, said", [
        (20.4, 49.6, "between 20 and 50"), (4.46, 11.2, "between 4.5 and 11"), (20.1, 20.3, "20")])
    def test_the_rates_are_rounded_to_what_an_estimate_can_claim(self, full, empty, said):
        assert rate_range(full, empty) == said


class TestARefusalNamesARealSize:
    def test_a_model_nothing_holds_is_priced_at_the_target_not_its_whole_window(self):
        """Scout opened at 10,485,760 tokens: 553 GiB and "14 nodes"."""
        s = sizer(10, shape=LLAMA_3_3_70B, window=10_485_760)
        size = s.pick()
        result = judged(s, size)
        assert (size.context, size.concurrency) == (TARGET_CONTEXT, 1)
        assert result.verdict is Verdict.WONT_FIT
        assert s.why(None, None, size, result).startswith("Nothing this long or shorter fits here now")

    def test_context_for_never_returns_a_window_nothing_holds(self):
        found = context_for(
            FitCalculator(), LLAMA_3_3_70B, make_plan(), [SPARK_01], max_seqs=1, kv_dtype="fp16",
            allocatable={SPARK_01.node_id: 10 * GIB}, native_window=10_485_760)
        assert found == TARGET_CONTEXT


class TestTheChoices:
    def test_the_default_is_the_balanced_choice(self):
        s = sizer(90)
        size, rows = s.pick(), {n: c for c in s.choices() for n in c["names"]}
        assert (rows["balanced"]["context"], rows["balanced"]["concurrency"]) == (size.context, size.concurrency)
        assert rows["balanced"]["total_bytes"] == judged(s, size).breakdown.total

    def test_they_run_from_many_short_requests_to_one_long_one(self):
        rows = {n: c for c in sizer(90).choices() for n in c["names"]}
        assert rows["more"]["concurrency"] >= rows["balanced"]["concurrency"] >= rows["longest"]["concurrency"] == 1
        assert rows["more"]["context"] <= rows["balanced"]["context"] < rows["longest"]["context"]

    def test_only_a_size_somebody_picks_may_use_the_rest(self):
        s = sizer(90)
        rows = {n: c for c in s.choices() for n in c["names"]}
        assert rows["more"]["total_bytes"] > rows["balanced"]["total_bytes"]
        assert rows["more"]["total_bytes"] <= s.held_back[SPARK_01.node_id]

    def test_two_that_come_out_the_same_are_one_row_with_both_names(self):
        s = sizer(smallest_room(sizer(100), 32_768) + 1)
        assert ["balanced", "longest"] in [c["names"] for c in s.choices()]

    def test_nothing_is_offered_that_the_gate_refuses(self):
        assert sizer(10, shape=LLAMA_3_3_70B).choices() == []

    def test_where_the_engine_fixes_the_requests_only_the_length_is_a_choice(self):
        rows = sizer(100, engine_concurrency=1).choices()
        assert [(c["names"], c["concurrency"]) for c in rows] == [(["more", "balanced"], 1), (["longest"], 1)]


@pytest.mark.parametrize("context, concurrency, said", [
    (8192, 2, "Both numbers are yours."),
    (8192, None, "The length is yours, then 16 requests, the most derate picks by itself."),
    (200_000, None, "The length is yours, then 1 request: a second would use memory derate keeps free."),
    (100_000, None, "The length is yours, then more requests, in up to half of the memory left after the first."),
    (None, 2, "Requests at once is yours. Length: 64k tokens, the most derate picks by itself."),
    (None, None, "Chosen for you: 64k tokens first, then more requests, "
                 "in up to half of the memory left after the first."),
])
def test_why_says_whose_numbers_these_are(context, concurrency, said):
    s = sizer(100)
    size = s.pick(context, concurrency)
    assert s.why(context, concurrency, size, judged(s, size)) == said


def test_why_does_not_call_the_stand_in_for_an_unstated_window_the_longest_that_fits():
    s = sizer(100, window=None)
    size = s.pick(None, 2)
    assert s.why(None, 2, size, judged(s, size)) == (
        "Requests at once is yours. Length: 8,192 tokens, because this model does not say how long a context it takes.")
    tight = sizer(smallest_room(s, 4096) + 0.1, window=None)
    size = tight.pick()
    assert size.context < 8192
    assert "does not say how long" not in tight.why(None, None, size, judged(tight, size))


def test_why_says_when_the_requests_stopped_at_the_most_derate_picks():
    s = sizer(100, window=8192)
    size = s.pick()
    assert size.concurrency == MAX_DERIVED_CONCURRENCY
    assert s.why(None, None, size, judged(s, size)) == (
        "Chosen for you: all 8,192 tokens this model can take first, "
        "then 16 requests, the most derate picks by itself.")


def test_why_does_not_credit_memory_for_what_the_engine_or_the_model_decided():
    one = sizer(100, engine_concurrency=1)
    assert one.why(8192, None, one.pick(8192), None) == "The length is yours. Requests at once: 1, this engine's own number."
    measured = sizer(100, runtime="ds4", engine_concurrency=1)
    size = Size(measured.window(1) or 8192, 1, GateCharges(runtime="ds4"))
    assert "this model can take" not in measured.why(None, None, size, None)
    small = sizer(100, window=8192)
    assert small.why(None, 2, small.pick(None, 2), None) == (
        "Requests at once is yours. Length: all 8,192 tokens this model can take.")
    tight = sizer(40)
    size = tight.pick(200_000)
    assert judged(tight, size).verdict is Verdict.WONT_FIT
    assert tight.why(200_000, None, size, judged(tight, size)) == (
        "The length is yours, and not even one request of it fits here now.")


class TestThePlanRoute:
    def test_a_verdict_survives_sizes_that_cannot_be_worked_out(self, monkeypatch):
        from tests.unit.test_speculative import _client, _plan_body

        def broken(self):
            raise RuntimeError("no live reading")

        monkeypatch.setattr(Sizer, "choices", broken)
        with _client() as client:
            answer = client.post("/api/plan", json=_plan_body(model_id=QWEN3_30B_A3B.model_id))
        assert answer.status_code == 200 and answer.json()["sizes"] == [] and answer.json()["fit"]

    def test_it_opens_on_64k_offers_the_choices_and_says_why(self):
        from tests.unit.test_speculative import _client, _plan_body

        with _client() as client:
            body = client.post("/api/plan", json=_plan_body(model_id=QWEN3_30B_A3B.model_id)).json()
        balanced = next(c for c in body["sizes"] if "balanced" in c["names"])
        assert (balanced["context"], balanced["concurrency"]) == (body["context"], body["concurrency"])
        assert body["size_reason"].startswith("Chosen for you: ")

    def test_a_named_size_does_not_change_what_is_offered(self):
        from tests.unit.test_speculative import _client, _plan_body

        with _client() as client:
            free = client.post("/api/plan", json=_plan_body(model_id=QWEN3_30B_A3B.model_id)).json()
            named = client.post("/api/plan", json=_plan_body(
                model_id=QWEN3_30B_A3B.model_id, context=8192, concurrency=2)).json()
        assert named["sizes"] == free["sizes"]
        assert named["size_reason"] == "Both numbers are yours."

    def test_a_longer_default_never_takes_a_second_machine(self):
        """Four requests at 64k need two Sparks and four at 4,096 need one. The
        placement is judged at the short one, and the length gives way."""
        from tests.unit.test_gateway import make_node_profile
        from tests.unit.test_speculative import _client, _plan_body
        import tests.fixtures as fx

        with _client() as client:
            deps = client.app.state.ctx.deps
            deps.registry.states = [fx.node_state(make_node_profile(n)) for n in ("spark-01", "spark-02")]
            body = client.post("/api/plan", json=_plan_body(dtype="fp8", concurrency=4)).json()
        assert len(body["plan"]["node_ids"]) == 1
        assert MIN_USEFUL_CONTEXT < body["context"] < TARGET_CONTEXT
        assert body["size_reason"] == (
            "Requests at once is yours. Length: 8,192 tokens, "
            "because this model does not say how long a context it takes."
        )
