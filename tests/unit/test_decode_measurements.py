"""Decode measurements must compare the same tokens, context and prediction.

Engine counters, durable records and sweep arithmetic must preserve those scopes;
a plausible rate filed under the wrong workload is still a false measurement.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.contracts import DeploymentOrigin, EngineOptions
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
    from backend.models.bench.engine_records import DecodeRecord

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
    from backend.models.bench.engine_records import DecodeRecord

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
    from backend.models.bench.engine_records import DecodeRecord
    from backend.models.bench.measurements import band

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
    from backend.models.bench.engine_records import (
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
    from backend.models.bench.engine_records import load_decode_all

    (tmp_path / "broken.json").write_text("{not json")
    assert load_decode_all(directory=tmp_path) == []


# --- the decode sweep's arithmetic ------------------------------------------
#
# The sweep itself needs hardware and is not collected, but the number it exists
# to produce -- the share of the bandwidth decoding really achieved -- is
# pure, and its printout is judged on it being correct.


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




# --- what live traffic writes down -------------------------------------------


def _hub(monkeypatch, tmp_path, beside=(), **dep):
    import types

    from backend.contracts import DeploymentOrigin, DeploymentState
    from backend.models.bench import engine_records, kv_scrape
    from backend.serving.gateway.metrics import MetricsHub
    from tests import fixtures as fx

    monkeypatch.setattr(engine_records, "decode_records_dir", lambda: tmp_path)
    monkeypatch.setattr(kv_scrape, "engine_version", lambda runtime, image=None: "0.35.0")
    fields = dict(
        deployment_id="d-1", runtime="vllm", state=DeploymentState.READY, served_name="m",
        backend_url="http://x/v1", shape=fx.GPT_OSS_120B, speculative=None, speculative_tokens=0,
        enforce_eager=False, image=None, kv_dtype=None, fit=None, extra_args=(), custom_command=(),
        engine_options=EngineOptions(), context_length=8192, plan=types.SimpleNamespace(world_size=1, node_ids=["spark-01"]),
        origin=DeploymentOrigin.LAUNCHED,
    )
    deployment = types.SimpleNamespace(**{**fields, **dep})
    return MetricsHub(
        registry=types.SimpleNamespace(
            list_nodes=lambda: [types.SimpleNamespace(profile=fx.SPARK_01)]),
        deployments=types.SimpleNamespace(list=lambda: [deployment, *beside]),
        stats=None, settings=None,
    )


def _page(requests, tokens, seconds, *, running=0, finished=None, prompt=100):
    return "\n".join(f"vllm:{name}{{engine=\"0\"}} {value}" for name, value in {
        "num_requests_running": running, "num_requests_waiting": 0,
        "generation_tokens_total": tokens, "prompt_tokens_total": prompt * requests,
        "request_generation_tokens_sum": tokens if finished is None else finished,
        "request_decode_time_seconds_sum": seconds, "request_decode_time_seconds_count": requests,
    }.items())


def _scrapes(hub, monkeypatch, *pages):
    import asyncio

    from backend.models.bench import metrics_scrape

    for page in pages:
        monkeypatch.setattr(metrics_scrape, "fetch", lambda url, page=page: page)
        asyncio.run(hub._sample_prefix_cache())


def test_one_request_alone_is_recorded_and_teaches_the_gate(monkeypatch, tmp_path):
    from backend.models.bench.engine_records import load_decode_all, speed_samples

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch,
             _page(3, 900, 20), _page(3, 1100, 20, running=1), _page(4, 1301, 30))
    (record,) = load_decode_all(directory=tmp_path)
    assert (record.decode_tps, record.tokens, record.requests) == (40.0, 400, 1)
    assert record.mean_context_tokens == 100 + 401 / 2 and record.moe_blocks == 36
    (sample,) = speed_samples("NVIDIA GB10", "vllm", "0.35.0", directory=tmp_path)
    assert sample.exact and sample.decode_tps == 40.0 and sample.bytes_per_token > 2e9
    assert speed_samples("NVIDIA GB10", "sglang", "0.35.0", directory=tmp_path) == []
    # Another build's rate, or an unread one's, teaches and does not answer.
    for other in ("0.36.0", None):
        assert [s.exact for s in speed_samples("NVIDIA GB10", "vllm", other, directory=tmp_path)] == [False]


@pytest.mark.parametrize("pages", [
    (_page(3, 900, 20), _page(5, 1702, 40)),                  # two requests: did they overlap?
    (_page(3, 900, 20, running=1), _page(4, 1301, 30)),       # started before the first reading
    (_page(3, 900, 20), _page(4, 1401, 30, finished=1301)),   # an aborted request's tokens too
    (_page(3, 900, 20), _page(4, 950, 21)),                   # too short to time
], ids=["two", "cut", "aborted", "short"])
def test_a_window_that_is_not_one_whole_request_is_not(monkeypatch, tmp_path, pages):
    from backend.models.bench.engine_records import load_decode_all

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch, *pages)
    assert load_decode_all(directory=tmp_path) == []


@pytest.mark.parametrize("dep", [
    {"speculative": object()}, {"enforce_eager": True},
    {"extra_args": ("--speculative-config", "{}")}, {"custom_command": ("vllm", "serve")},
    {"engine_options": EngineOptions(cpu_offload_gb=6)},
    {"origin": DeploymentOrigin.ADOPTED},  # its flags were never read: it may offload
])
def test_a_launch_that_is_not_ordinary_decode_is_not_recorded(monkeypatch, tmp_path, dep):
    from backend.models.bench.engine_records import load_decode_all

    _scrapes(_hub(monkeypatch, tmp_path, **dep), monkeypatch, _page(3, 900, 20), _page(4, 1301, 30))
    assert load_decode_all(directory=tmp_path) == []


@pytest.mark.parametrize("state, runtime", [("READY", "sglang"), ("LAUNCHING", "vllm")])
def test_a_request_beside_another_engine_is_not_one_machines_rate(monkeypatch, tmp_path, state, runtime):
    """Its counters say it ran alone in its engine, not on the machine: filed
    beside eight sequences of another model, gpt-oss-120b read 10 tok/s."""
    import types

    from backend.contracts import DeploymentState
    from backend.models.bench.engine_records import load_decode_all

    def neighbour(node):
        return types.SimpleNamespace(
            deployment_id="d-2", runtime=runtime, state=DeploymentState[state], backend_url="http://y/v1",
            plan=types.SimpleNamespace(world_size=1, node_ids=[node]))

    for node, kept in (("spark-01", 0), ("spark-02", 1)):
        _scrapes(_hub(monkeypatch, tmp_path, beside=[neighbour(node)]), monkeypatch,
                 _page(3, 900, 20), _page(4, 1301, 30))
        assert len(load_decode_all(directory=tmp_path)) == kept


def test_a_reading_from_before_an_outage_starts_no_window(monkeypatch, tmp_path):
    """A failed scrape can hide a restart, whose counters begin again."""
    from backend.models.bench.engine_records import load_decode_all

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch, _page(3, 900, 20), None, _page(4, 1301, 30))
    assert load_decode_all(directory=tmp_path) == []


def test_a_record_without_its_cost_never_dilutes_one_with_it(monkeypatch, tmp_path):
    """The decode sweep filed no bytes, and averaging its zero in taught the
    fit that the model was eleven times lighter."""
    import dataclasses

    from backend.models.bench.engine_records import load_decode_all, save_decode

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch, _page(3, 900, 20), _page(4, 1301, 30))
    (record,) = load_decode_all(directory=tmp_path)
    save_decode(dataclasses.replace(record, bytes_per_token=0.0, tokens=4000.0), directory=tmp_path)
    assert load_decode_all(directory=tmp_path) == [record]


def test_the_sweep_files_what_the_gate_learns_from():
    from backend.models.bench.engine_records import read_per_token
    from tests import fixtures as fx
    from tests.decode_sweep import record_for

    record = record_for(_measured(), {"gpu_name": "g", "memory_bandwidth_gbps": 273.0}, "1", fx.QWEN3_30B_A3B)
    cost = read_per_token(fx.QWEN3_30B_A3B, 272.0, None, "vllm")
    assert record.bytes_per_token == cost["bytes_per_token"] > record.weight_bytes > 0
    assert record.moe_blocks == 48


def test_a_damaged_record_is_skipped_not_raised(monkeypatch, tmp_path):
    import json

    from backend.models.bench.engine_records import load_decode_all

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch, _page(3, 900, 20), _page(4, 1301, 30))
    (path,) = tmp_path.glob("*.json")
    good = json.loads(path.read_text())
    for name in ("decode_tps", "measured_at", "bytes_per_token", "moe_blocks"):
        path.write_text(json.dumps({**good, name: None}))
        assert load_decode_all(directory=tmp_path) == []


def test_records_under_one_key_add_up(monkeypatch, tmp_path):
    from backend.models.bench.engine_records import load_decode_all

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch,
             _page(3, 900, 20), _page(4, 1301, 30), _page(5, 1702, 50))
    (record,) = load_decode_all(directory=tmp_path)
    assert (record.requests, record.tokens) == (2, 800)
    assert record.decode_tps == pytest.approx(800 / 30, abs=0.01)


def test_an_image_nobody_probed_has_no_version(monkeypatch):
    """A worker of another GPU generation runs another build: its records were
    filed under the coordinator's version."""
    import types

    from backend.models.bench.kv_scrape import engine_version
    from backend.models.resolver import support

    monkeypatch.setattr(support, "probed",
                        lambda runtime: types.SimpleNamespace(image="vllm:latest", version="0.28.1"))
    assert engine_version("vllm") == engine_version("vllm", "vllm:latest") == "0.28.1"
    assert engine_version("vllm", "vllm:sm86") is None


def test_a_counter_that_is_not_a_number_is_no_reading(monkeypatch, tmp_path):
    """One infinite counter held the metrics loop, and with it the gateway:
    rounding infinity down to a power of two never ends."""
    from backend.models.bench import metrics_scrape
    from backend.models.bench.engine_records import load_decode_all
    from backend.models.bench.measurements import band

    assert [s.name for s in metrics_scrape.parse("a 1\nb +Inf\nc NaN\nd -Inf\ne 2")] == ["a", "e"]
    for value in (float("inf"), float("nan")):
        with pytest.raises(ValueError):
            band(value)
    page = _page(4, 1301, 30).replace("prompt_tokens_total{engine=\"0\"} 400", "prompt_tokens_total{engine=\"0\"} +Inf")
    assert "+Inf" in page
    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch, _page(3, 900, 20), page)
    assert all(r.context_band < 2**20 for r in load_decode_all(directory=tmp_path))


@pytest.mark.parametrize("tokens, seconds, prompt", [
    (1301, 30, 10**15),       # a prompt no context holds
    (1301, 20.001, 100),      # faster than the memory is read
    (1301, 10**300, 100),     # a step that never ends
    (1301, 20020, 100),       # fifty seconds a token
])
def test_a_rate_no_launch_could_make_is_not_filed(monkeypatch, tmp_path, tokens, seconds, prompt):
    """One such record, finite and absurd, failed every plan on its GPU until
    somebody deleted the file."""
    from backend.models.bench.engine_records import load_decode_all

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch,
             _page(3, 900, 20).replace(" 300", " 0"), _page(4, tokens, seconds, prompt=prompt))
    assert load_decode_all(directory=tmp_path) == []


def test_an_absurd_record_already_on_disk_fails_nothing(monkeypatch, tmp_path):
    import dataclasses
    import json

    from backend.models.bench.engine_records import load_decode_all

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch, _page(3, 900, 20), _page(4, 1301, 30))
    (path,) = tmp_path.glob("*.json")
    (good,) = load_decode_all(directory=tmp_path)
    for change in ({"bytes_per_token": 1e300}, {"decode_tps": 1e300}, {"decode_tps": 1e-300}):
        path.write_text(json.dumps({**dataclasses.asdict(good), **change}))
        assert load_decode_all(directory=tmp_path) == []


def test_a_rate_is_cited_only_for_the_launch_it_was_taken_on(monkeypatch, tmp_path):
    """A single-card vLLM rate stood beside an SGLang plan and a two-rank one."""
    import types

    from backend.models.bench import engine_records
    from backend.serving.gateway import internal_api
    from tests import fixtures as fx

    _scrapes(_hub(monkeypatch, tmp_path), monkeypatch, _page(3, 900, 20), _page(4, 1301, 30))
    monkeypatch.setattr(engine_records, "decode_records_dir", lambda: tmp_path)
    ask = lambda runtime="vllm", world=1, version="0.35.0": internal_api._measured_decode(  # noqa: E731
        fx.GPT_OSS_120B, types.SimpleNamespace(world_size=world), runtime, version, [fx.SPARK_01], 8192)
    assert ask()["decode_tps"] == 40.0
    assert ask("sglang") is ask(world=2) is ask(version=None) is ask(version="0.36.0") is None
