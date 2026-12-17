"""`fit/speed.py`: how fast a model decodes, learned from models that were
measured. The hard cases are the sweep's own (2026-12-15): every
mixture-of-experts model had been promised two to three times its real speed."""

from __future__ import annotations

import dataclasses

import pytest

from backend.contracts import FitRequest
from backend.models.fit import speed
from backend.models.fit.calculator import FitCalculator
from backend.models.fit.decode import DecodeFacts, decode_estimate, predict_decode_tps, weight_bytes_per_token
from backend.models.fit.speed import GB10, MEASURED, RTX_3090_TI, SpeedSample, estimate
from tests.fixtures import GPT_OSS_120B, LLAMA_3_3_70B, SPARK_01
from tests.unit.test_fit import make_plan


def tps(found) -> tuple[float, float]:
    return 1e3 / found.slow_ms, 1e3 / found.fast_ms


def sample(model, tps_, *, gpu="NVIDIA H100", gb=2.0, blocks=0, exact=False):
    return SpeedSample(model, gpu, 3000.0, gb * 1e9, blocks, tps_, exact)


@pytest.mark.parametrize("s", MEASURED, ids=lambda s: f"{s.gpu_name[-7:]}-{s.model_id}")
def test_every_measured_model_lands_in_its_own_range(s):
    low, high = tps(estimate(s.gpu_name, s.bandwidth_gbps, s.bytes_per_token, s.moe_blocks))
    assert low <= s.decode_tps <= high


def test_models_derate_has_never_seen_land_in_range_too(monkeypatch):
    """The honest test: each model predicted from a fit that never saw it, of
    every type in the sweep and with none of them named. A range built from a
    few misses is sometimes missed itself, so this holds the rate and the size
    of that. One efficiency constant managed 9 of the first 19, and was out by 2x."""
    missed = {}
    for s in MEASURED:
        monkeypatch.setattr(speed, "MEASURED", tuple(m for m in MEASURED if m is not s))
        low, high = tps(estimate(s.gpu_name, s.bandwidth_gbps, s.bytes_per_token, s.moe_blocks))
        if not low <= s.decode_tps <= high:
            missed[s.model_id, s.gpu_name] = max(low / s.decode_tps, s.decode_tps / high)
        monkeypatch.undo()
    assert len(missed) <= 0.15 * len(MEASURED) and max(missed.values(), default=1) < 1.2, missed


def test_expert_blocks_cost_time_their_bytes_do_not_show():
    dense = estimate(GB10, 273.0, 2e9, 0)
    moe = estimate(GB10, 273.0, 2e9, 48)
    assert moe.fast_ms > 1.5 * dense.slow_ms


def test_expert_blocks_are_counted_from_the_shape():
    assert speed.moe_blocks(LLAMA_3_3_70B) == 0
    assert speed.moe_blocks(GPT_OSS_120B) == 36
    apart = dataclasses.replace(GPT_OSS_120B, cache_layout=(
        ("full", 6, 8, 128, 0, 0), ("none", 23, 0, 0, 0, 0)))
    assert speed.moe_blocks(apart) == 23
    assert speed.moe_blocks(dataclasses.replace(apart, num_loops=2)) == 46


def test_no_step_is_faster_than_reading_its_bytes():
    for gpu in (GB10, RTX_3090_TI, "NVIDIA H100", ""):
        for gigabytes in (0.1, 5, 140):
            found = estimate(gpu, 273.0, gigabytes * 1e9, 0)
            assert found.fast_ms >= gigabytes * 1e9 / 273e6
            assert found.slow_ms >= found.fast_ms


def test_a_gpu_nobody_measured_is_wide_and_says_so():
    known, unknown = estimate(GB10, 273.0, 2e9, 24), estimate("NVIDIA H100", 273.0, 2e9, 24)
    assert unknown.slow_ms / unknown.fast_ms > known.slow_ms / known.fast_ms
    assert unknown.basis == (
        "A wide estimate: no model measured on NVIDIA H100 with this engine, so the range "
        f"spans what {GB10} and {RTX_3090_TI} would do with this machine's memory bandwidth."
    )


def test_an_engine_nobody_measured_does_not_borrow_vllms_range():
    vllm = estimate(GB10, 273.0, 2e9, 0)
    other = estimate(GB10, 273.0, 2e9, 0, shipped=False)
    assert other.slow_ms / other.fast_ms > vllm.slow_ms / vllm.fast_ms
    assert "no model measured on NVIDIA GB10 with this engine" in other.basis


def test_one_measurement_on_a_new_gpu_moves_every_other_model_on_it():
    before = estimate("NVIDIA H100", 3000.0, 8e9, 0)
    after = estimate("NVIDIA H100", 3000.0, 8e9, 0, measured=[sample("a/slow", 60.0)])
    assert after.slow_ms > before.slow_ms and after.fast_ms > before.fast_ms
    assert "only 1 model measured on NVIDIA H100" in after.basis


def test_a_gpu_with_no_expert_model_says_so_and_spans_free_to_full_price():
    dense = [sample(f"a/{i}", t, gb=g) for i, (t, g) in
             enumerate([(700.0, 2), (400.0, 5), (250.0, 9), (150.0, 16), (90.0, 28)])]
    found = estimate("NVIDIA H100", 3000.0, 2e9, 48, measured=dense)
    plain = estimate("NVIDIA H100", 3000.0, 2e9, 0, measured=dense)
    assert found.fast_ms == pytest.approx(plain.fast_ms) and found.slow_ms > 2 * plain.slow_ms
    assert "no mixture-of-experts model measured on NVIDIA H100" in found.basis


def test_a_measurement_of_this_model_replaces_the_estimate():
    row = dataclasses.replace(sample("acme/m", 300.0, exact=True), weight_bytes=1e9)
    plain_estimate = estimate("NVIDIA H100", 3000.0, row.bytes_per_token, 0)
    mine = dict(model_id="acme/m", weight_bytes=1e9)
    found = estimate("NVIDIA H100", 3000.0, row.bytes_per_token, 0, **mine, measured=[row])
    low, high = tps(found)
    assert low < 300.0 < high and high / low < 1.15
    assert found.basis == ("Measured: this model decoded at 300 tok/s on this NVIDIA H100, "
                           "one sequence at a time. The rest of the range, from an empty context to a "
                           "full one, is worked out from that.")
    assert found.measured and not plain_estimate.measured
    # A fuller cache is read on top of what was measured.
    fuller = estimate("NVIDIA H100", 3000.0, 2 * row.bytes_per_token, 0, **mine, measured=[row])
    assert tps(fuller)[1] < low
    # Another model's record, another build's, or another quantization's of the
    # same repository does not answer for this one.
    for change in ({"model_id": "acme/other"}, {"exact": False}, {"weight_bytes": 2e9}, {"weight_bytes": 0.0}):
        assert not estimate("NVIDIA H100", 3000.0, 2e9, 0, **mine,
                            measured=[dataclasses.replace(row, **change)]).basis.startswith("Measured")


def test_the_record_nearest_the_context_answers_and_says_its_own():
    """A long, slow request filed last answered for an empty cache too, and the
    sentence did not say which context it was. Under 10 tok/s a whole number
    lands outside its own range."""
    short = dataclasses.replace(sample("acme/m", 43.0, gb=2, exact=True), context=256, weight_bytes=1e9)
    long = dataclasses.replace(sample("acme/m", 5.6, gb=9, exact=True), context=65536, weight_bytes=1e9)
    ask = lambda gb: estimate("NVIDIA H100", 3000.0, gb * 1e9, 0, model_id="acme/m", weight_bytes=1e9,  # noqa: E731
                              measured=[short, long])
    assert "43 tok/s on this NVIDIA H100 at about 256 tokens of context" in ask(2.1).basis
    assert "5.6 tok/s on this NVIDIA H100 at about 65,536 tokens of context" in ask(8).basis


def test_the_gate_says_where_its_range_came_from():
    req = FitRequest(shape=GPT_OSS_120B, context_length=8192, max_concurrent_seqs=1, kv_dtype="auto",
                     plan=make_plan(node_ids=[SPARK_01.node_id]))
    plain = FitCalculator().check(req, [SPARK_01])
    assert plain.decode_basis and plain.predicted_decode_tps < plain.predicted_decode_tps_empty

    row = SpeedSample(GPT_OSS_120B.model_id, SPARK_01.gpu_name, 273.0, 3e9, 36, 33.0, True,
                      weight_bytes=weight_bytes_per_token(GPT_OSS_120B))
    asked = []
    calc = FitCalculator(speed_samples=lambda node, runtime: asked.append((node.node_id, runtime)) or [row])
    result = calc.check(req, [SPARK_01])
    assert result.decode_basis.startswith("Measured: this model decoded at 33")
    assert result.decode_measured and not plain.decode_measured  # the card hides its own line on this
    assert asked == [(SPARK_01.node_id, "vllm")]
    # One no GPU could have made is as good as none: it raised out of the gate.
    for absurd in (dict(bytes_per_token=1e300), dict(bytes_per_token=1e300, decode_tps=1e-290), dict(decode_tps=1e9),
                   dict(decode_tps=0.02)):
        bad = dataclasses.replace(row, **absurd)
        assert FitCalculator(speed_samples=lambda *_, bad=bad: [bad]).check(req, [SPARK_01]) == plain
    # A split launch is not what one GPU measured.
    assert not calc.decode_facts(SPARK_01, "vllm", world_size=2).measured[0].exact
    assert not calc.decode_facts(SPARK_01, "sglang").shipped


def test_the_single_figure_is_the_slow_end():
    facts = DecodeFacts(GB10)
    found = decode_estimate(LLAMA_3_3_70B, 273.0, 0, facts)
    assert predict_decode_tps(LLAMA_3_3_70B, 273.0, 0, facts) == 1e3 / found.slow_ms
    assert predict_decode_tps(LLAMA_3_3_70B, 0.0, 0, facts) == 0.0
