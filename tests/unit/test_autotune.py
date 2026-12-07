"""What derate chooses on the operator's behalf (`backend/models/autotune/`).

Each test pins a decision an operator would notice going the wrong way: a
speech model sent to vllm, a benchmark that said sglang is faster ignored, a
2-bit quant picked for "throughput", a 3% faster estimate costing a precision
step.
"""

from __future__ import annotations

from types import SimpleNamespace

from backend.models.autotune.choice import MEASURED, RULE
from backend.models.autotune.engine import bench_tps, choose_engine, has_gpu_memory
from backend.models.autotune.variant import choose_variant


def everything(_engine):
    return True, None


def engine(**over):
    args = dict(modality="text", dtype="bf16", has_gpu=True, supported=everything)
    args.update(over)
    return choose_engine(**args)


# --------------------------------------------------------------------------
# engine
# --------------------------------------------------------------------------


def test_what_the_checkpoint_is_decides_first():
    assert engine(modality="speech").value == "tts"
    assert engine(dtype="q4_k_m").value == "llamacpp"
    # An fp16 GGUF: the file says GGUF where the dtype does not.
    assert engine(dtype="fp16", model_id="org/m-GGUF/m-fp16.gguf").value == "llamacpp"
    assert engine(has_gpu=False).value == "llamacpp"


def test_a_fallback_names_why_the_first_choice_was_refused():
    choice = engine(dtype="q4_k_m", supported=lambda e: (e != "llamacpp", "llamacpp says no"))
    assert choice.value == "vllm"
    assert choice.reason.startswith("vllm: llamacpp was the first choice") and "llamacpp says no" in choice.reason


def test_one_gpu_is_enough_and_no_roster_is_not_a_cpu_cluster():
    gpu, cpu = SimpleNamespace(addressable_memory=128), SimpleNamespace(addressable_memory=0)
    assert has_gpu_memory([gpu, cpu]) is True
    assert has_gpu_memory([cpu, cpu]) is False
    # A registry that has not answered must not send every model to the CPU.
    assert has_gpu_memory([]) is True


def test_a_text_model_on_gpus_goes_to_vllm_by_rule_and_says_so():
    choice = engine()
    assert (choice.value, choice.evidence) == ("vllm", RULE)
    assert "speculative" in choice.reason and "measured" in choice.reason


def test_a_benchmark_that_found_another_engine_faster_wins():
    choice = engine(measured={"vllm": 40.0, "sglang": 50.0})
    assert (choice.value, choice.evidence) == ("sglang", MEASURED)
    assert "50.0" in choice.reason and "vllm 40.0" in choice.reason


def test_a_measured_difference_inside_the_noise_does_not_switch_engines():
    choice = engine(measured={"vllm": 40.0, "sglang": 41.0})
    assert (choice.value, choice.evidence) == ("vllm", MEASURED)


def test_speculative_decoding_keeps_vllm_however_fast_sglang_measured():
    choice = engine(measured={"vllm": 40.0, "sglang": 90.0}, needs_speculative=True)
    assert choice.value == "vllm"
    assert any(v == "sglang" and "speculative" in r for v, r in choice.passed_over)


def test_a_refused_engine_is_passed_over_with_its_own_sentence():
    def no_vllm(e):
        return (False, "Foo is not in vllm's supported architecture list") if e == "vllm" else (True, None)

    choice = engine(supported=no_vllm)
    assert choice.value == "sglang"
    assert ("vllm", "Foo is not in vllm's supported architecture list") in choice.passed_over


def test_when_every_engine_refuses_the_refusal_is_the_answer():
    choice = engine(supported=lambda e: (False, f"{e} says no"))
    assert choice.value == "vllm" and choice.reason == "vllm says no"


def test_bench_tps_reads_only_this_gpu_and_the_nearest_user_count():
    def rec(runtime, gpu, points, state="done", model="m"):
        return SimpleNamespace(model_id=model, runtime=runtime, gpu_name=gpu, state=state, points=points)

    found = bench_tps([
        rec("vllm", "GB10", [{"users": 1, "tps_each_mean": 30}, {"users": 8, "tps_each_mean": 20}]),
        rec("sglang", "H100", [{"users": 1, "tps_each_mean": 99}]),
        rec("sglang", "GB10", [{"users": 1, "tps_each_mean": 70}], state="failed"),
        rec("vllm", "GB10", [{"users": 1, "tps_each_mean": 80}], model="other"),
    ], "m", "GB10", users=1)
    assert found == {"vllm": 30.0}


# --------------------------------------------------------------------------
# variant
# --------------------------------------------------------------------------


def row(label, bpw, tps, seqs, *, fits=True, repo="org/m"):
    return {"repo_id": f"{repo}-{label}", "label": label, "dtype": label, "gguf_file": None,
            "bits_per_weight": bpw, "predicted_decode_tps": tps, "max_seqs": seqs,
            "fits": fits, "launchable": True}


LADDER = [row("bf16", 16, 20, 2), row("fp8", 8, 38, 10), row("awq", 4.5, 60, 14), row("q2", 2.5, 90, 20)]


def test_quality_is_the_highest_precision_that_fits():
    assert choose_variant(LADDER, "quality").value == "org/m-bf16"


def test_throughput_weighs_how_many_users_it_holds_above_the_floor():
    choice = choose_variant(LADDER, "throughput")
    assert choice.value == "org/m-awq"   # 840 tok/s across users; q2 is below the floor
    assert "bf16 also fits but serves less" in choice.reason


def test_a_near_tie_goes_to_the_higher_precision():
    ladder = [row("fp8", 8, 50, 10), row("awq", 4.5, 52, 10)]
    assert choose_variant(ladder, "throughput").value == "org/m-fp8"


def test_latency_is_the_fastest_single_stream_above_the_floor():
    assert choose_variant(LADDER, "latency").value == "org/m-awq"


def test_a_benchmark_overrides_the_prediction_and_is_named_as_one():
    choice = choose_variant(LADDER, "throughput", measured={"org/m-fp8": 1000.0})
    assert (choice.value, choice.evidence) == ("org/m-fp8", MEASURED)
    assert "benchmarked here" in choice.reason


def test_nothing_that_fits_is_no_recommendation():
    assert choose_variant([row("bf16", 16, 20, 2, fits=False)], "throughput") is None


def test_throughput_counts_the_users_a_row_seats_not_the_one_it_was_asked_at():
    """The ladder sizes every row at the request's concurrency (often 1); what
    a smaller checkpoint buys is seats, read off `users_fit`."""
    big = {**row("bf16", 16, 30, 1), "users_fit": 2}
    small = {**row("fp8", 8, 40, 1), "users_fit": 12}
    assert choose_variant([big, small], "throughput").value == "org/m-fp8"
    assert choose_variant([big, small], "latency").value == "org/m-fp8"
    assert choose_variant([big, {**small, "predicted_decode_tps": 25}], "latency").value == "org/m-bf16"


def test_a_gguf_is_only_picked_on_a_gpu_cluster_when_nothing_else_fits():
    # A GGUF's dtype is often a plain bf16; the file is what makes it one.
    gguf = {**row("BF16", 16, 20, 2), "family": "float", "gguf_file": "m-BF16.gguf"}
    plain = row("bf16", 16, 20, 2)
    assert choose_variant([gguf, plain], "quality").value == "org/m-bf16"
    assert choose_variant([gguf], "quality").value.endswith("m-BF16.gguf")
    assert choose_variant([gguf, plain], "quality", gpu=False).value.endswith("m-BF16.gguf")
