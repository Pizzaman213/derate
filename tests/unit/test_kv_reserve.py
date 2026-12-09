"""The measured KV reservation: record what the cache held, then reserve that.

The gate reserves every sequence at full context, and `--kv-cache-memory-bytes`
turns that worst case into memory the engine physically holds. A deployment
whose traffic never came close leaves the difference idle, on a machine whose
memory is shared with everything else on it. ``kv_reserve="measured"`` trims a
launch to the measured peak plus headroom -- opt-in, never below one
full-context sequence, never above what the gate approved, and back to the
worst case the moment a record shows the cache ran out.
"""

from __future__ import annotations

import pytest

from backend.contracts import DeploymentState as S
from backend.models.bench import kv_usage as M
from backend.models.deploy import store
from backend.models.deploy.kv_reserve import kv_reserve_refusal, kv_reserve_with_default
from backend.models.deploy.manager import DeploymentManager, default_served_name
from backend.models.deploy.relaunch import launch_request_from
from backend.serving.gateway.internal_api import _launch_options
from backend.serving.gateway.settings import GatewaySettings
from tests import fixtures as fx
from tests.unit.test_deploy import FakeProbe, make_manager, wait_for

GIB = fx.GIB


def _fold(previous, usage, *, reserved=8 * GIB, approved=8 * GIB, preemptions=0.0, now=1.0):
    return M.fold_kv_usage(
        previous,
        served_name="qwen",
        kv_dtype="fp16",
        context_length=8192,
        reserved_bytes=reserved,
        approved_bytes=approved,
        usage=usage,
        running=2,
        waiting=0,
        preemptions=preemptions,
        now=now,
    )


def _record(peak_usage=0.25, samples=M.KV_MIN_SAMPLES, preemptions=0.0, reserved=8 * GIB):
    rec = None
    for i in range(samples):
        rec = _fold(rec, peak_usage if i == 0 else 0.01, reserved=reserved, now=float(i + 1))
    if preemptions:
        rec = _fold(rec, 0.01, reserved=reserved, preemptions=preemptions)
    return rec


class TestTheRecord:
    def test_it_keeps_the_peak_in_bytes_of_what_the_engine_was_given(self):
        rec = _fold(_fold(None, 0.10), 0.40)
        rec = _fold(rec, 0.20)
        assert rec.peak_usage == pytest.approx(0.40)
        assert rec.peak_used_bytes == int(0.40 * 8 * GIB)
        assert rec.samples == 3 and not rec.saturated

    def test_a_different_reservation_starts_a_new_record(self):
        """A peak measured against a large cache is never read against a
        small one: the fraction means something else."""
        rec = _fold(_fold(None, 0.9), 0.9)
        trimmed = _fold(rec, 0.1, reserved=2 * GIB, now=5.0)
        assert trimmed.samples == 1
        assert trimmed.peak_used_bytes == int(0.1 * 2 * GIB)
        assert trimmed.since == 5.0

    def test_a_full_cache_or_a_preemption_is_saturation(self):
        assert _fold(None, M.KV_SATURATED_USAGE).saturated
        assert _fold(None, 0.1, preemptions=1).saturated

    def test_it_round_trips_and_misses_on_any_other_width_or_context(self, tmp_path):
        rec = _fold(None, 0.3)
        M.save_kv_usage(rec, directory=tmp_path)
        assert M.load_kv_usage("qwen", "fp16", 8192, directory=tmp_path) == rec
        assert M.load_kv_usage("qwen", "fp8", 8192, directory=tmp_path) is None
        assert M.load_kv_usage("qwen", "fp16", 4096, directory=tmp_path) is None


class TestTheReservation:
    WORST, FLOOR = 8 * GIB, 1 * GIB

    def _ask(self, record, headroom=M.KV_MEASURED_HEADROOM):
        return M.measured_kv_reservation(
            record, worst_case_bytes=self.WORST, floor_bytes=self.FLOOR, headroom=headroom
        )

    def test_nothing_measured_keeps_the_worst_case_and_says_so(self):
        got = self._ask(None)
        assert got.bytes is None and "nothing has measured" in got.said

    def test_too_few_readings_keep_the_worst_case(self):
        got = self._ask(_record(samples=M.KV_MIN_SAMPLES - 1))
        assert got.bytes is None and f"{M.KV_MIN_SAMPLES - 1} of the" in got.said

    def test_a_cache_that_ran_out_keeps_the_worst_case(self):
        got = self._ask(_record(preemptions=3))
        assert got.bytes is None and "preempted 3" in got.said

    def test_a_quiet_model_is_trimmed_to_its_peak_plus_headroom(self):
        rec = _record(peak_usage=0.25)  # 2 GiB of 8
        got = self._ask(rec)
        assert got.bytes == int(rec.peak_used_bytes * M.KV_MEASURED_HEADROOM)
        assert "worst_case" in got.said, "the sentence names the way back"

    def test_never_below_one_full_context_sequence(self):
        got = self._ask(_record(peak_usage=0.01))
        assert got.bytes == self.FLOOR

    def test_a_peak_from_another_plan_is_not_used(self):
        """Same name, width and context, but the record was measured at TP=2
        (half the cache per rank) and this launch is TP=1: the breaker's repro
        reserved 7 GiB of 22.5 where the traffic needed about 11."""
        rec = _record(peak_usage=0.25)
        got = M.measured_kv_reservation(
            rec, worst_case_bytes=2 * self.WORST, floor_bytes=self.FLOOR,
        )
        assert got.bytes is None and "another's" in got.said

    def test_a_replan_starts_the_record_over(self):
        rec = _fold(_fold(None, 0.9), 0.9)
        assert _fold(rec, 0.1, approved=16 * GIB).samples == 1

    def test_never_a_trim_that_trims_nothing(self):
        got = self._ask(_record(peak_usage=0.9), headroom=1.2)
        assert got.bytes is None and "needs all of it" in got.said


class TestTheLaunch:
    def _launch(self, tmp_path, **kw):
        fit = fx.fits()
        fit.breakdown.kv_cache = 8 * GIB
        manager = make_manager(tmp_path, probe=FakeProbe())
        dep = manager.launch(
            fx.QWEN3_30B_A3B, fx.single_node_plan(), fit, "vllm", 8192, 8, **kw
        )
        assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
        argv = manager.adapter.launches[-1]
        self.log = list(manager._records[dep.deployment_id].log_lines)
        return manager.get(dep.deployment_id), int(argv[argv.index("--kv-cache-memory-bytes") + 1])

    def _measured(self, served_name, peak_usage):
        rec = None
        for i in range(M.KV_MIN_SAMPLES):
            rec = M.fold_kv_usage(
                rec, served_name=served_name, kv_dtype=None, context_length=8192,
                reserved_bytes=8 * GIB, approved_bytes=8 * GIB,
                usage=peak_usage if i == 0 else 0.0,
                running=1, waiting=0, preemptions=0, now=float(i + 1),
            )
        M.save_kv_usage(rec)

    def test_worst_case_is_the_default_and_reserves_what_the_gate_approved(self, tmp_path):
        dep, asked = self._launch(tmp_path)
        assert dep.kv_reserve == "worst_case" and dep.kv_reserved_bytes is None
        assert asked == 8 * GIB + DeploymentManager.KV_CACHE_LAUNCH_MARGIN_BYTES

    def test_measured_reserves_the_peak_and_records_what_it_gave(self, tmp_path):
        self._measured(default_served_name(fx.QWEN3_30B_A3B), 0.25)
        dep, asked = self._launch(tmp_path, kv_reserve="measured")
        want = int(2 * GIB * M.KV_MEASURED_HEADROOM)
        assert dep.kv_reserved_bytes == want
        assert asked == want + DeploymentManager.KV_CACHE_LAUNCH_MARGIN_BYTES
        assert any("instead of 8.0 GiB" in line for line in self.log)

    def test_measured_with_nothing_recorded_launches_at_the_worst_case(self, tmp_path):
        dep, asked = self._launch(tmp_path, kv_reserve="measured")
        assert dep.kv_reserved_bytes is None
        assert asked == 8 * GIB + DeploymentManager.KV_CACHE_LAUNCH_MARGIN_BYTES


class TestRefusedRatherThanDropped:
    def test_an_engine_not_told_a_byte_budget_refuses_measured(self):
        said = kv_reserve_refusal("sglang", "measured")
        assert said and "sglang" in said and "worst_case" in said
        assert kv_reserve_refusal("sglang", "worst_case") is None
        assert kv_reserve_refusal("vllm", "measured") is None

    @pytest.mark.parametrize("bad", ["auto", "", None, 3])
    def test_an_unknown_policy_is_refused(self, bad):
        assert kv_reserve_refusal("vllm", bad)

    @pytest.mark.parametrize("bad", [1.0, 3.5, True, "2"])
    def test_headroom_out_of_range_is_refused(self, bad):
        assert kv_reserve_refusal("vllm", "measured", bad)

    def test_the_request_parser_refuses_the_same_values(self):
        with pytest.raises(ValueError):
            _launch_options({"kv_reserve": "auto"})
        with pytest.raises(ValueError):
            _launch_options({"kv_reserve_headroom": 9})
        assert _launch_options({"kv_reserve": "measured"})["kv_reserve"] == "measured"


class TestTheCoordinatorDefault:
    def test_it_applies_where_the_engine_can_hear_it(self):
        settings = GatewaySettings(kv_reserve_default="measured", kv_measured_headroom=1.5)
        assert kv_reserve_with_default({}, "vllm", settings.kv_reserve_default, settings.kv_measured_headroom) == {
            "kv_reserve": "measured", "kv_reserve_headroom": 1.5,
        }

    def test_it_never_turns_another_engine_into_a_refusal(self):
        settings = GatewaySettings(kv_reserve_default="measured")
        assert kv_reserve_with_default({}, "sglang", settings.kv_reserve_default, None) == {}

    def test_a_named_policy_wins(self):
        settings = GatewaySettings(kv_reserve_default="measured")
        assert kv_reserve_with_default({"kv_reserve": "worst_case"}, "vllm", settings.kv_reserve_default, None) == {
            "kv_reserve": "worst_case",
        }


class TestItSurvivesTheRecordAndARelaunch:
    def _dep(self):
        dep = fx_deployment()
        dep.kv_reserve = "measured"
        dep.kv_reserve_headroom = 1.5
        dep.kv_reserved_bytes = 3 * GIB
        return dep

    def test_the_store_round_trips_all_three(self):
        dep = self._dep()
        back = store.decode(store.encode(dep))
        assert (back.kv_reserve, back.kv_reserve_headroom, back.kv_reserved_bytes) == (
            "measured", 1.5, 3 * GIB,
        )

    def test_a_record_from_before_the_fields_reads_as_the_worst_case(self):
        raw = store.encode(fx_deployment())
        for key in ("kv_reserve", "kv_reserve_headroom", "kv_reserved_bytes"):
            raw.pop(key)
        back = store.decode(raw)
        assert (back.kv_reserve, back.kv_reserve_headroom, back.kv_reserved_bytes) == (
            "worst_case", None, None,
        )

    def test_a_relaunch_names_the_policy_rather_than_taking_the_default(self):
        body = launch_request_from(self._dep())
        assert body["kv_reserve"] == "measured" and body["kv_reserve_headroom"] == 1.5


class TestTheMetricsLoopWritesIt:
    def _hub(self):
        from backend.serving.gateway.metrics import MetricsHub
        from backend.serving.gateway.stats import StatsRegistry

        return MetricsHub(
            registry=None, deployments=None, stats=StatsRegistry(), settings=GatewaySettings()
        )

    def test_a_window_is_folded_against_what_the_engine_was_given(self):
        from backend.models.bench.metrics_scrape import EngineLoad

        hub, dep = self._hub(), fx_deployment()
        dep.kv_reserved_bytes = 4 * GIB  # the last launch trimmed it
        hub._remember_kv_usage(
            dep, EngineLoad(kv_cache_usage=0.5, requests_running=3, requests_waiting=0),
            EngineLoad(preemptions=0.0),
        )
        rec = M.load_kv_usage(dep.served_name, dep.kv_dtype, dep.context_length)
        assert rec is not None and rec.reserved_bytes == 4 * GIB
        assert rec.peak_used_bytes == 2 * GIB and rec.peak_running == 3

    def test_an_engine_that_reported_no_usage_writes_nothing(self):
        from backend.models.bench.metrics_scrape import EngineLoad

        hub, dep = self._hub(), fx_deployment()
        hub._remember_kv_usage(dep, EngineLoad(), None)
        assert M.load_kv_usage(dep.served_name, dep.kv_dtype, dep.context_length) is None


class TestWhatTheReviewBroke:
    """Each of these was a reproduction before it was a test."""

    def test_a_huge_headroom_is_a_400_not_an_overflow(self):
        huge = 10**400
        with pytest.raises(ValueError):
            _launch_options({"kv_reserve_headroom": huge})
        assert kv_reserve_refusal("vllm", "measured", huge)

    @pytest.mark.parametrize("bad", [float("inf"), float("nan")])
    def test_a_non_finite_headroom_is_refused(self, bad):
        with pytest.raises(ValueError):
            _launch_options({"kv_reserve_headroom": bad})

    def test_names_that_sanitize_alike_keep_their_own_record(self, tmp_path):
        for name, peak in (("org/m", 0.2), ("org:m", 0.7)):
            rec = M.fold_kv_usage(
                None, served_name=name, kv_dtype="fp16", context_length=8192,
                reserved_bytes=8 * GIB, usage=peak, running=1, waiting=0,
                preemptions=0, now=1.0,
            )
            M.save_kv_usage(rec, directory=tmp_path)
        assert M.load_kv_usage("org/m", "fp16", 8192, directory=tmp_path).peak_usage == 0.2
        assert M.load_kv_usage("org:m", "fp16", 8192, directory=tmp_path).peak_usage == 0.7

    def test_a_long_name_keeps_its_width_and_context_in_the_key(self, tmp_path):
        name = "x" * 300
        rec = M.fold_kv_usage(
            None, served_name=name, kv_dtype="fp8", context_length=4096,
            reserved_bytes=8 * GIB, usage=0.5, running=1, waiting=0,
            preemptions=0, now=1.0,
        )
        M.save_kv_usage(rec, directory=tmp_path)
        assert M.load_kv_usage(name, "fp8", 4096, directory=tmp_path) == rec
        assert M.load_kv_usage(name, "auto", 8192, directory=tmp_path) is None

    def test_a_record_under_the_right_key_for_another_deployment_misses(self, tmp_path):
        path = M.save_kv_usage(_fold(None, 0.3), directory=tmp_path)
        path.write_text(path.read_text().replace('"qwen"', '"someone-else"'))
        assert M.load_kv_usage("qwen", "fp16", 8192, directory=tmp_path) is None

    def test_an_infinite_gauge_never_reaches_the_record(self, tmp_path):
        rec = M.fold_kv_usage(
            None, served_name="qwen", kv_dtype="fp16", context_length=8192,
            reserved_bytes=8 * GIB, usage=0.4, running=float("inf"),
            waiting=float("nan"), preemptions=float("inf"), now=1.0,
        )
        assert (rec.peak_running, rec.peak_waiting, rec.preemptions) == (0.0, 0.0, 0.0)
        path = M.save_kv_usage(rec, directory=tmp_path)
        assert "Infinity" not in path.read_text()

    def test_a_nan_usage_reading_is_not_a_sample(self):
        rec = _fold(None, 0.3)
        assert _fold(rec, float("nan")).samples == rec.samples

    def test_the_scraper_drops_what_its_comment_said_it_dropped(self):
        from backend.models.bench.metrics_scrape import parse

        got = parse("a 1\nb NaN\nc +Inf\nd -Inf\ne 2.5\n")
        assert [(s.name, s.value) for s in got] == [("a", 1.0), ("e", 2.5)]

    def test_a_headroom_with_nothing_to_apply_it_to_is_refused(self):
        said = kv_reserve_refusal("vllm", "worst_case", 1.5)
        assert said and "measured" in said

    def test_a_damaged_record_decodes_to_the_worst_case(self):
        raw = store.encode(fx_deployment())
        raw.update(kv_reserve="bogus", kv_reserve_headroom=99)
        back = store.decode(raw)
        assert (back.kv_reserve, back.kv_reserve_headroom) == ("worst_case", None)

    def test_admission_charges_against_what_the_engine_holds(self):
        from backend.serving.gateway.admission import AdmissionController

        gate = AdmissionController(
            registry=None, fit=None, deployments=None, settings=GatewaySettings()
        )
        dep = fx_deployment()
        dep.fit.breakdown.kv_cache = 8 * GIB
        assert gate.kv_budget(dep) == 8 * GIB
        dep.kv_reserved_bytes = 3 * GIB  # a measured launch trimmed it
        assert gate.kv_budget(dep) == 3 * GIB


def fx_deployment():
    from tests.unit.test_gateway import make_deployment

    return make_deployment("d-a", "qwen", backend_url="http://x/v1")
