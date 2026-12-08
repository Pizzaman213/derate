"""Decode measurements must compare the same tokens, context and prediction.

Engine counters, durable records and sweep arithmetic must preserve those scopes;
a plausible rate filed under the wrong workload is still a false measurement.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.models.bench import metrics_scrape


# --- the engine's own load: KV cache, preemptions, and a MEASURED decode rate


LOAD_REAL = Path(__file__).resolve().parents[1] / "fixtures" / "vllm_engine_load_real.txt"


def _load() -> metrics_scrape.EngineLoad:
    return metrics_scrape.engine_load(LOAD_REAL.read_text())


def test_kv_cache_usage_is_a_fraction_whatever_the_series_is_called():
    """`vllm:kv_cache_usage_perc` is 0..1. Its own HELP says "1 means 100
    percent usage", and reading the name instead of the help would be wrong by
    100x on the single number the fit gate exists to predict."""
    body = "\n".join(
        [
            "# HELP vllm:kv_cache_usage_perc KV-cache usage. 1 means 100 percent usage.",
            "# TYPE vllm:kv_cache_usage_perc gauge",
            'vllm:kv_cache_usage_perc{engine="0",model_name="m"} 0.42',
        ]
    )
    assert metrics_scrape.engine_load(body).kv_cache_usage == 0.42


def test_the_older_series_name_is_still_read():
    """vLLM renamed gpu_cache_usage_perc to kv_cache_usage_perc. The name moved,
    the meaning did not, and a deployment pinned to an older image must not
    silently report nothing."""
    body = 'vllm:gpu_cache_usage_perc{engine="0",model_name="m"} 0.7'
    assert metrics_scrape.engine_load(body).kv_cache_usage == 0.7


def test_a_fraction_is_maxed_across_ranks_while_counters_are_summed():
    """Two different aggregations in one parse, and getting it backwards is a
    real number on a screen. Tensor-parallel ranks each hold a shard of ONE
    logical cache, so adding 0.4 and 0.4 would report 80% for a cache at 40%.
    The fullest rank is the honest answer: it is the one that preempts first,
    and preemption is what the number is for."""
    body = "\n".join(
        [
            'vllm:kv_cache_usage_perc{engine="0"} 0.4',
            'vllm:kv_cache_usage_perc{engine="1"} 0.6',
            'vllm:num_preemptions_total{engine="0"} 3.0',
            'vllm:num_preemptions_total{engine="1"} 4.0',
        ]
    )
    found = metrics_scrape.engine_load(body)
    assert found.kv_cache_usage == 0.6, "the fullest shard, not the sum"
    assert found.preemptions == 7.0, "but preemptions are events and do sum"


def test_an_absent_gauge_is_unknown_rather_than_empty():
    """None, not 0.0. An engine holding no cache and an engine that never
    reported one are different facts, and 0.0 is a measurement."""
    found = metrics_scrape.engine_load("vllm:num_preemptions_total 1.0")
    assert found.kv_cache_usage is None
    assert found.requests_running is None
    assert found.preemptions == 1.0, "the counter still read"


def test_the_measured_decode_rate_excludes_the_token_prefill_produced():
    """The correction that makes the numerator and denominator the same window.

    generation_tokens counts every token, including each request's first -- and
    the first comes out of PREFILL, which is not inside
    request_decode_time_seconds. On long requests the correction is noise; on
    forty ten-token requests it is 10% of the answer.
    """
    body = "\n".join(
        [
            "vllm:generation_tokens_total 400.0",
            "vllm:request_decode_time_seconds_sum 4.0",
            "vllm:request_decode_time_seconds_count 40.0",
        ]
    )
    found = metrics_scrape.engine_load(body)
    assert found.decode_tps == 90.0, "(400 - 40) / 4.0, not 400 / 4.0"


def test_an_idle_engine_has_no_decode_rate():
    """None rather than 0.0, for the reason every rate in this package is:
    a fabricated zero would drag any average that included it down."""
    assert metrics_scrape.engine_load("vllm:generation_tokens_total 0.0").decode_tps is None


def test_the_real_engines_load_parses():
    """Captured off the live engine on this box, after four real requests."""
    found = _load()
    assert found.kv_cache_usage == 0.0, "idle at capture time, and that is a reading"
    assert found.preemptions == 0.0
    assert found.generation_tokens == 924.0
    assert found.decode_count == 4.0
    assert found.decode_time_s == pytest.approx(7.633, abs=0.01)
    # 920 decode tokens over 7.633s. The fit gate predicted 61.5 for this same
    # deployment; this is the number that says so.
    assert found.decode_tps == pytest.approx(120.5, abs=0.5)


def test_a_restarted_engine_does_not_report_a_negative_rate():
    """Counters reset on restart. Clamped per field, same as spec_decode."""
    before = metrics_scrape.EngineLoad(generation_tokens=900.0, decode_time_s=7.0,
                                       decode_count=4.0, preemptions=5.0)
    after = metrics_scrape.EngineLoad(generation_tokens=10.0, decode_time_s=0.1,
                                      decode_count=1.0, preemptions=0.0)
    window = metrics_scrape.load_delta(before, after)
    assert window.generation_tokens == 0.0
    assert window.preemptions == 0.0
    assert window.decode_tps is None, "no rate beats a wrong one"


# --- measured decode, and what it is allowed to be filed under --------------


def test_a_decode_record_carries_the_prediction_it_disagrees_with():
    """The ratio has to travel WITH the measurement, not be recomputed later.

    `predict_decode_tps` takes the context length as an input, so recomputing a
    ratio against a deployment that has since been relaunched at a different
    context would compare two different questions and call it drift.
    """
    from backend.models.bench.measurements import DecodeRecord

    record = DecodeRecord(
        model_id="Qwen/Qwen3-0.6B", gpu_name="NVIDIA GB10",
        memory_bandwidth_gbps=273.0, runtime_version="0.28.1rc1",
        context_band=256, concurrency_band=1, decode_tps=120.5, tokens=920.0,
        decode_seconds=7.633, requests=4.0, predicted_tps=61.47, measured_at=0.0,
    )
    assert record.ratio == pytest.approx(1.96, abs=0.01)
    assert "ctx256" in record.filename() and "seq1" in record.filename()


def test_a_measurement_with_no_prediction_has_no_ratio():
    """None, not 1.0. A deployment adopted rather than launched through the fit
    gate has no prediction, and inventing agreement would hide that."""
    from backend.models.bench.measurements import DecodeRecord

    record = DecodeRecord(
        model_id="m", gpu_name="g", memory_bandwidth_gbps=1.0, runtime_version="v",
        context_band=1, concurrency_band=1, decode_tps=10.0, tokens=1.0,
        decode_seconds=1.0, requests=1.0, predicted_tps=None, measured_at=0.0,
    )
    assert record.ratio is None


def test_the_context_band_is_what_separates_two_honest_measurements():
    """The 61.5-vs-120.5 gap lives here.

    Decode reads the cache for the tokens actually present, so the same engine
    IS faster at 256 tokens of context than at 8192. Filing both under one key
    would make a correctly-working engine look like it was drifting.
    """
    from backend.models.bench.measurements import DecodeRecord, band

    def rec(ctx, tps):
        return DecodeRecord(
            model_id="m", gpu_name="g", memory_bandwidth_gbps=273.0,
            runtime_version="v", context_band=ctx, concurrency_band=1,
            decode_tps=tps, tokens=900.0, decode_seconds=7.0, requests=4.0,
            predicted_tps=61.5, measured_at=0.0,
        )

    assert rec(256, 120.5).key() != rec(8192, 62.0).key()
    assert band(248) == 128 and band(8192) == 8192


def test_bands_round_down_to_a_power_of_two():
    """Banded because a record per distinct context length is a directory
    nobody can match against, and because the rate is smooth in it -- 3000
    tokens and 3100 are the same measurement."""
    from backend.models.bench.measurements import band

    assert [band(x) for x in (0, 1, 3, 300, 512, 3000, 8192)] == [
        1, 1, 2, 256, 512, 2048, 8192,
    ]


def test_a_decode_record_round_trips_and_a_miss_is_empty(tmp_path):
    """A mismatch on any key component MISSES rather than approximating --
    the rule SpecRecord already follows, for the identical reason."""
    from backend.models.bench.measurements import (
        DecodeRecord, matching_decode, save_decode,
    )

    record = DecodeRecord(
        model_id="Qwen/Qwen3-0.6B", gpu_name="NVIDIA GB10",
        memory_bandwidth_gbps=273.0, runtime_version="0.28.1rc1",
        context_band=256, concurrency_band=1, decode_tps=120.5, tokens=920.0,
        decode_seconds=7.633, requests=4.0, predicted_tps=61.47, measured_at=1.0,
    )
    assert save_decode(record, directory=tmp_path) is not None
    assert matching_decode(
        "Qwen/Qwen3-0.6B", gpu_name="NVIDIA GB10", directory=tmp_path
    )[0].decode_tps == 120.5
    assert matching_decode(
        "Qwen/Qwen3-0.6B", gpu_name="A100", directory=tmp_path
    ) == [], "a different part is a different measurement"
    assert matching_decode(
        "Qwen/Qwen3-0.6B", runtime_version="0.29.0", directory=tmp_path
    ) == [], "and so is a different runtime"


def test_a_corrupt_decode_record_is_skipped_rather_than_raised(tmp_path):
    """One bad file must not take out every other measurement on the box."""
    from backend.models.bench.measurements import load_decode_all

    (tmp_path / "broken.json").write_text("{not json")
    assert load_decode_all(directory=tmp_path) == []


# --- the decode sweep's arithmetic ------------------------------------------
#
# The sweep itself needs hardware and is not collected, but the number it exists
# to produce -- what DECODE_EFFICIENCY would have to be for the gate to have
# been right -- is pure, and a recalibration rests on it being correct.


def _measured(**kw):
    from tests.decode_sweep import Measured

    base = dict(
        model_id="Qwen/Qwen3-0.6B", served_name="Qwen3-0.6B", deployment_id="d-1",
        context_length=8192, decode_tps=123.5, tokens=920.0, decode_seconds=7.45,
        requests=10.0, mean_sequence=272.0, client_tps=118.0,
        predicted_tps=61.47, predicted_tps_empty=99.9,
        weights_bytes=1_503_300_328, kv_cache_bytes=939_524_096,
        kv_cache_usage=0.0, preemptions=0.0,
    )
    base.update(kw)
    return Measured(**base)


def test_the_implied_efficiency_solves_the_gates_own_arithmetic():
    """Hand-checked against the real numbers off a GB10.

    1.503 GB of weights plus 0.940 GB of cache prorated to 272 tokens of 8192
    is 1.5345 GB moved per decoded token; 273 GB/s over that is a 177.9 tok/s
    ceiling; 123.5 measured against it is 0.694. If this drifts, every
    recalibration built on it drifts with it.
    """
    assert _measured().implied_efficiency(273.0) == pytest.approx(0.694, abs=0.001)


def test_the_cache_term_is_prorated_by_how_full_the_context_actually_got():
    """The whole reason the gate was wrong by a VARYING multiple.

    Charging the cache at the full context makes a long-context launch look far
    slower than it decodes, and the error grows with the context asked for. A
    measurement taken at 272 tokens has to be judged against the cache at 272
    tokens, not at 8192.
    """
    short = _measured(mean_sequence=272.0).implied_efficiency(273.0)
    full = _measured(mean_sequence=8192.0).implied_efficiency(273.0)
    assert full > short, "the same rate against a bigger cache implies more efficiency"
    # And the full-context case is exactly the gate's own denominator.
    assert full == pytest.approx(
        123.5 / (273e9 / (1_503_300_328 + 939_524_096)), abs=1e-6
    )


def test_an_efficiency_needs_a_bandwidth_and_a_context_to_mean_anything():
    """None rather than a number, on the same terms as everything else here."""
    assert _measured().implied_efficiency(0.0) is None
    assert _measured(context_length=0).implied_efficiency(273.0) is None


def test_the_ratio_is_none_when_nothing_predicted_it():
    """A deployment adopted rather than launched through the gate has no
    prediction, and inventing agreement would hide that."""
    assert _measured(predicted_tps=None).ratio is None
    assert _measured().ratio == pytest.approx(123.5 / 61.47, abs=1e-6)


def test_padding_only_ever_grows_a_prompt():
    """The band a record is filed under comes from the engine's own token
    counts, so this only has to get the cache into the right neighbourhood --
    but it must never truncate the prompt it was given."""
    from tests.decode_sweep import pad

    assert pad("hello", 0) == "hello"
    assert pad("hello", 200).endswith("hello")
    assert len(pad("hello", 200)) > len(pad("hello", 50))


