"""The planner across the hardware derate serves, against the real fit gate.

One row per machine kind and model kind: a Spark, a Spark pair, a 5090 PC,
a 2x5090 PC, two of those, mixed GPUs, mixed CPU architectures, an 8-GPU
box, a CPU box. Each asserts the shape, the machines and the reason, so the
README's five rules are checked where they matter rather than restated.
"""

from __future__ import annotations

import dataclasses

import pytest

from backend.contracts import DeviceClass, GpuDevice, ModelShape, NodeProfile, ParallelismKind
from backend.models.fit import FitCalculator
from backend.models.planner import Ask, IllegalDegrees, Refused, pick_engine, place

from tests.fixtures import (
    GPT_OSS_120B,
    LLAMA_3_3_70B,
    QWEN3_30B_A3B,
    RTX_5090,
    SPARK_01,
    SPARK_02,
    TWO_5090,
    WS_3090,
)

GIB = 1024**3
FIT = FitCalculator()

QWEN3_14B = ModelShape(
    model_id="Qwen/Qwen3-14B", num_layers=40, hidden_size=5120, num_attention_heads=40,
    num_kv_heads=8, vocab_size=151936, total_params=14_770_000_000, dtype="bf16", head_dim=128,
)
QWEN25_32B = ModelShape(
    model_id="Qwen/Qwen2.5-32B-Instruct", num_layers=64, hidden_size=5120, num_attention_heads=40,
    num_kv_heads=8, vocab_size=152064, total_params=32_760_000_000, dtype="bf16", head_dim=128,
)
QWEN3_8B = ModelShape(
    model_id="Qwen/Qwen3-8B", num_layers=36, hidden_size=4096, num_attention_heads=32,
    num_kv_heads=8, vocab_size=151936, total_params=8_190_000_000, dtype="bf16", head_dim=128,
)
LLAMA_1B_GGUF = dataclasses.replace(
    QWEN3_8B, model_id="bartowski/Llama-3.2-1B-Instruct-GGUF/Llama-3.2-1B-Instruct-Q4_K_M.gguf",
    num_layers=16, hidden_size=2048, num_attention_heads=32, num_kv_heads=8, total_params=1_240_000_000,
    dtype="q4_k_m",
)

TWO_5090_B = dataclasses.replace(TWO_5090, node_id="two-5090-b", hostname="b", address="192.168.11.23")


def _h100(i: int) -> GpuDevice:
    return GpuDevice(index=i, uuid=f"GPU-H100-{i}", name="NVIDIA H100 80GB HBM3",
                     total_memory=80 * GIB, addressable_memory=79 * GIB, memory_bandwidth_gbps=3350.0)


EIGHT_H100 = NodeProfile(
    node_id="dgx-h100", hostname="dgx-h100", address="192.168.11.30", device_class=DeviceClass.DISCRETE,
    gpu_name="NVIDIA H100 80GB HBM3", gpu_count=8, total_memory=640 * GIB, addressable_memory=632 * GIB,
    memory_bandwidth_gbps=3350.0, compute_capability="9.0", driver_version="580.95.05", arch="amd64",
    gpus=tuple(_h100(i) for i in range(8)),
)
PI = NodeProfile(
    node_id="pi", hostname="pi", address="192.168.11.40", device_class=DeviceClass.CPU, gpu_name="",
    gpu_count=0, total_memory=8 * GIB, addressable_memory=0, memory_bandwidth_gbps=0.0,
    compute_capability="", driver_version="", arch="arm64",
)


def run(shape, nodes, *, runtime="vllm", context=4096, concurrency=1, kv_dtype="auto", **kw):
    ask = Ask(shape=shape, nodes=nodes, runtime=runtime, kv_dtype=kv_dtype,
              context=context, concurrency=concurrency, **kw)
    return place(ask, FIT)


def degrees(plan):
    return (plan.tensor_parallel, plan.pipeline_parallel, plan.expert_parallel, plan.node_ids)


# -- rule 3: fewest machines, then fewest GPUs --------------------------------


@pytest.mark.parametrize(
    "shape, nodes, want",
    [
        # One Spark holds a 61 GB model: never split it.
        (QWEN3_30B_A3B, [SPARK_01, SPARK_02], (1, 1, 1, ["spark-01"])),
        # 141 GB of bf16 needs both Sparks: one GPU each, pipeline across.
        (LLAMA_3_3_70B, [SPARK_01, SPARK_02], (1, 2, 1, ["spark-01", "spark-02"])),
        # 16 GB on a 5090: one card.
        (QWEN3_8B, [RTX_5090], (1, 1, 1, ["rtx-5090"])),
        # 30 GB of weights plus a 32k cache outgrow one 32 GB card: both cards of one PC.
        # 65 GB: no single 2x5090 PC; two of them, TP inside each, PP across.
        (QWEN25_32B, [TWO_5090, TWO_5090_B], (2, 2, 1, ["two-5090", "two-5090-b"])),
        # 141 GB on an 8xH100 box: two of its cards, not eight.
        (LLAMA_3_3_70B, [EIGHT_H100], (2, 1, 1, ["dgx-h100"])),
        # The biggest machine is filled first: the 5090, not the 3090.
        (QWEN3_8B, [WS_3090, RTX_5090], (1, 1, 1, ["rtx-5090"])),
    ],
    ids=["spark-fits-one", "spark-pair", "5090", "two-2x5090", "8xh100", "mixed-gpus"],
)
def test_fewest_machines_then_fewest_gpus(shape, nodes, want):
    assert degrees(run(shape, nodes).plan) == want


def test_a_longer_context_takes_the_second_card_of_the_same_pc():
    assert degrees(run(QWEN3_14B, [TWO_5090]).plan) == (1, 1, 1, ["two-5090"])
    assert degrees(run(QWEN3_14B, [TWO_5090], context=32768).plan) == (2, 1, 1, ["two-5090"])


def test_moe_inside_one_machine_gets_expert_parallel_over_its_tp_ranks():
    fp8 = dataclasses.replace(QWEN3_30B_A3B, dtype="fp8")  # ~30 GB + four 32k sequences: two cards
    plan = run(fp8, [TWO_5090], context=32768, concurrency=4).plan
    assert (plan.tensor_parallel, plan.expert_parallel, plan.kind) == (2, 2, ParallelismKind.SINGLE_NODE)


def test_reason_names_the_shape_the_machines_and_the_default_split():
    plan = run(LLAMA_3_3_70B, [SPARK_01, SPARK_02]).plan
    assert plan.kind is ParallelismKind.PIPELINE
    assert plan.reason == (
        "PP=2 on 2 machines (spark-01, spark-02): the fewest GPUs (2 GPUs) that hold this "
        "model, tensor parallel inside each machine and pipeline across them (the default split)."
    )
    assert plan.rejected == ["one GPU on spark-01: does not fit"]


def test_nothing_fits_returns_the_widest_shape_for_the_gate_to_refuse():
    plan = run(LLAMA_3_3_70B, [TWO_5090]).plan
    assert (plan.tensor_parallel, plan.pipeline_parallel) == (2, 1)
    assert plan.rejected == ["one GPU on two-5090: does not fit"]
    assert plan.reason.startswith("Nothing on these machines holds this model right now; TP=2 on two-5090")


def test_a_context_past_the_trained_window_is_sized_at_the_window():
    # Audio8-TTS (2048-token window) asked at the 4096 default: the gate refuses
    # past the window whatever the memory, so every shape "did not fit" and the
    # plan said "Nothing on these machines holds this model" beside a verdict of
    # fits (3090 bed, 2026-12-10). No split fixes a window: the gate says that.
    tts = dataclasses.replace(QWEN3_8B, model_id="Audio8/Audio8-TTS-Preview-0.6b", num_layers=24,
                              hidden_size=896, num_attention_heads=14, num_kv_heads=2,
                              total_params=601_159_424, head_dim=64)
    plan = run(tts, [WS_3090], context=4096, native_window=2048).plan
    assert plan.reason == "one GPU on ws-3090: the fewest GPUs (1 GPU) that hold this model."
    assert plan.rejected == []


# -- rule 2 and the hard refusals ---------------------------------------------


def test_machines_of_another_cpu_architecture_are_left_out_and_named():
    out = run(LLAMA_3_3_70B, [SPARK_01, WS_3090, SPARK_02])
    assert out.plan.node_ids == ["spark-01", "spark-02"]
    assert out.notes == [
        "ws-3090 runs a different CPU architecture from spark-01, and one deployment "
        "runs one engine image, so it was left out."
    ]


def test_named_machines_of_mixed_architecture_are_refused():
    with pytest.raises(Refused) as exc:
        run(QWEN3_8B, [SPARK_01, WS_3090], pinned=True)
    assert exc.value.code == "mixed_architecture"


def test_an_engine_that_does_not_shard_gets_one_rank():
    plan = run(LLAMA_3_3_70B, [SPARK_01, SPARK_02], runtime="llamacpp").plan
    assert (plan.tensor_parallel, plan.pipeline_parallel, plan.node_ids) == (1, 1, ["spark-01"])


def test_a_cpu_box_is_sized_on_its_live_memory():
    plan = run(LLAMA_1B_GGUF, [PI], runtime="llamacpp", allocatable={"pi": 6 * GIB}).plan
    assert degrees(plan) == (1, 1, 1, ["pi"])
    assert not plan.reason.startswith("Nothing")


def test_pick_engine_takes_the_first_that_loads_it_and_can_run_here():
    loads = {"vllm": (False, "vllm cannot load q4_k_m weights"), "sglang": (False, "no gguf"),
             "tts": (False, "not speech"), "llamacpp": (True, "ok")}
    name = pick_engine(LLAMA_1B_GGUF, [PI], supports=lambda s, e: loads[e], runnable=lambda e, n: n)
    assert name == "llamacpp"
    with pytest.raises(ValueError, match="No engine here can serve .* as q4_k_m. vllm: no; .* llamacpp: no machine here can run it."):
        pick_engine(LLAMA_1B_GGUF, [PI], supports=lambda s, e: (e == "llamacpp", "no"), runnable=lambda e, n: [])


# -- rule 5: the operator's choices are constraints ---------------------------


def test_named_machines_are_all_used_in_the_order_given():
    plan = run(QWEN3_8B, [SPARK_02, SPARK_01], pinned=True).plan
    assert (plan.tensor_parallel, plan.pipeline_parallel, plan.node_ids) == (1, 2, ["spark-02", "spark-01"])
    assert plan.reason == ("PP=2 on 2 machines (spark-02, spark-01), the machines you chose: "
                           "1 GPU on each, the fewest that hold this model.")


def test_degrees_the_operator_set_are_used_exactly_even_across_machines():
    d = {"tensor_parallel": 2, "pipeline_parallel": 1, "expert_parallel": 1, "data_parallel": 1}
    plan = run(LLAMA_3_3_70B, [SPARK_01, SPARK_02], degrees=d).plan
    assert (plan.tensor_parallel, plan.pipeline_parallel, plan.kind) == (2, 1, ParallelismKind.TENSOR)
    assert plan.reason.endswith("the degrees you set.")


def test_degrees_that_do_not_fit_say_they_are_the_operators():
    # TP=2 on a machine with one GPU: the plan is the operator's, never "the
    # widest split" the planner searched to (seen on a Spark bed, 2026-12-10).
    d = {"tensor_parallel": 2, "pipeline_parallel": 1, "expert_parallel": 1, "data_parallel": 1}
    plan = run(QWEN3_8B, [SPARK_01], degrees=d, pinned=True).plan
    assert (plan.tensor_parallel, plan.node_ids) == (2, ["spark-01"])
    assert plan.reason == ("TP=2 on spark-01: the degrees you set, which these machines cannot hold "
                           "right now; the fit check says what to change.")


def test_illegal_degrees_are_refused_by_axis():
    d = {"tensor_parallel": 3, "pipeline_parallel": 1, "expert_parallel": 1, "data_parallel": 1}
    with pytest.raises(IllegalDegrees) as exc:
        run(LLAMA_3_3_70B, [SPARK_01, SPARK_02], degrees=d)
    assert exc.value.refusals[0].axis == "tensor_parallel"
    assert "num_attention_heads=64 is not divisible by 3" in exc.value.refusals[0].message


def test_named_machines_the_degrees_cannot_fill_are_refused():
    d = {"tensor_parallel": 1, "pipeline_parallel": 1, "expert_parallel": 1, "data_parallel": 1}
    with pytest.raises(Refused) as exc:
        run(QWEN3_8B, [SPARK_01, SPARK_02], pinned=True, degrees=d)
    assert exc.value.code == "placement_underfilled"
    assert exc.value.extra == {"unused_node_ids": ["spark-02"]}


def test_qwen4_has_one_rank():
    q4 = dataclasses.replace(GPT_OSS_120B, qwen4_cache=(18, 18, 1, 1, 1, 2, 1, 1))
    plan = run(q4, [SPARK_01, SPARK_02], kv_dtype="fp8").plan
    assert (plan.tensor_parallel, plan.pipeline_parallel, len(plan.node_ids)) == (1, 1, 1)


def test_a_ladder_on_a_cpu_box_is_priced_for_llama_cpp():
    """Only llama.cpp serves there. Priced as vLLM, a GGUF the plan took was
    listed as too big, for an attention workspace and tables only vLLM holds."""
    from backend.contracts import FitRequest, ParallelismPlan
    from backend.models.fit.capacity import ladder_context, largest_runnable

    box = dataclasses.replace(
        WS_3090, node_id="pi", device_class=DeviceClass.CPU, gpu_name="", gpu_count=0, gpus=(), total_memory=0,
        addressable_memory=0, memory_bandwidth_gbps=0.0, compute_capability="")
    model = dataclasses.replace(LLAMA_1B_GGUF, position_table_bytes=2 * GIB)
    plan = ParallelismPlan(kind=ParallelismKind.SINGLE_NODE, tensor_parallel=1, pipeline_parallel=1,
                           expert_parallel=1, data_parallel=1, node_ids=["pi"], reason="", measured_link_gbps=0.0,
                           rejected=[])
    asked = FitRequest(model, 4096, 1, "fp16", plan, runtime="llamacpp")
    need = FIT.check(asked, [box], allocatable={"pi": 100 * GIB}).breakdown.total
    budget = {"pi": need + 100 * 2**20}
    rows, _ = largest_runnable([(model, "q", None)], [box], context=4096, max_seqs=1, kv_dtype="fp16",
                               allocatable=budget, ladder=(), runtime="llamacpp")
    assert rows[0].total == need and rows[0].fits
    assert ladder_context([(model, "q", None)], [box], plan, max_seqs=1, kv_dtype="fp16",
                          allocatable=budget, runtime="llamacpp")[0] >= 4096
