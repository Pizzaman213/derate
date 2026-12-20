"""What vLLM takes beyond the model's files and cache (`fit/engine_room.py`).

gpt-oss-20b on a 24 GB 3090 was planned at 23.2 of 23.3 GiB and died allocating
its cache (2026-12-15): the engine already held 15.33 GiB where the gate had
charged 13.96. Every expert model in that sweep held more than its charge, and
no dense one did."""

from __future__ import annotations

import dataclasses
import re

import pytest

from backend.contracts import FitRequest, Verdict
from backend.models.fit.calculator import FitCalculator, activation_bytes, min_nodes_required
from backend.models.fit.constants import EXPERT_SETUP_DISCRETE, EXPERT_SETUP_UNIFIED
from backend.models.fit.engine_room import (
    engine_bytes,
    expert_padding_bytes,
    expert_setup_bytes,
    host_share_bytes,
    prefill_chunk,
    unpack_bytes,
    workspace_bytes,
)
from tests import fixtures as fx
from tests.unit.test_cache_layout import shape_of
from tests.unit.test_fit import make_plan

GIB = 2**30
MOE, DENSE = fx.QWEN3_30B_A3B, dataclasses.replace(
    fx.QWEN3_30B_A3B, num_experts=0, num_experts_per_token=0, active_params=None)


def check(shape, node, **kw):
    return FitCalculator().check(FitRequest(
        shape=shape, context_length=8192, max_concurrent_seqs=2, kv_dtype="auto",
        plan=make_plan(node_ids=[node.node_id]), weight_bytes=12 * GIB, **kw), [node])


@pytest.mark.parametrize("node, setup", [
    (fx.SPARK_01, EXPERT_SETUP_UNIFIED), (fx.WS_3090, EXPERT_SETUP_DISCRETE)], ids=["gb10", "3090"])
def test_an_expert_model_is_charged_its_setup_and_a_dense_one_is_not(node, setup):
    moe, dense = check(MOE, node), check(DENSE, node)
    assert moe.breakdown.framework_overhead - dense.breakdown.framework_overhead == setup
    said = [w for w in moe.warnings if "mixture-of-experts" in w]
    assert said == [f"the memory figure includes {setup / GIB:.1f} GiB this mixture-of-experts model needs on "
                    f"{node.node_id} on top of its files, because the engine stores expert weights in a "
                    "larger layout"]
    assert not [w for w in dense.warnings if "mixture-of-experts" in w]


def experts(dtype, hidden, width, blocks, count, matrices=3):
    return dataclasses.replace(
        MOE, dtype=dtype, hidden_size=hidden, num_layers=blocks, num_experts=count,
        routed_expert_params=blocks * count * matrices * hidden * width)


OSS_120B, OSS_20B = experts("mxfp4", 2880, 2880, 36, 128), experts("mxfp4", 2880, 2880, 24, 32)
SCOUT = experts("gptq_int4", 5120, 8192, 48, 16)
CODER, SUPER = experts("nvfp4", 2048, 512, 48, 512), experts("nvfp4", 4096, 448, 40, 512)
NANO = experts("nvfp4", 2688, 1856, 23, 128, matrices=2)


#: (GPU, model, GiB of files, activations and cache as charged, GiB the engine held).
HELD = [
    (fx.SPARK_01, OSS_120B, 60.77, 0.13, 4.79, 72.92),
    (fx.SPARK_01, OSS_20B, 12.82, 0.13, 48.05, 63.76),
    (fx.SPARK_01, SCOUT, 59.99, 0.67, 9.76, 75.85),
    (fx.SPARK_01, CODER, 44.30, 0.13, 8.25, 56.58),
    (fx.SPARK_01, SUPER, 72.42, 0.19, 0.90, 72.05),
    (fx.SPARK_01, NANO, 18.01, 0.12, 24.73, 48.13),  # its first launch, autotune included
    (fx.WS_3090, OSS_20B, 12.82, 0.14, 7.37, 23.37),
    (fx.WS_3090, NANO, 18.01, 0.12, 4.11, 23.51),
]


@pytest.mark.parametrize("node, shape, files, activations, cache, held", HELD)
def test_the_charge_covers_what_every_expert_model_held(node, shape, files, activations, cache, held):
    """The 2026-12-15 sweep. gpt-oss-120b held 2 GiB more than a flat setup
    charged: its experts are padded 9% when they are packed for the kernel."""
    charged = files + activations + cache + 1 + expert_setup_bytes(shape, node) / GIB
    assert held <= charged


@pytest.mark.parametrize("shape, grew", [
    (OSS_120B, 5.37), (OSS_20B, 0.98), (NANO, 0.66), (CODER, 0.01), (SUPER, 0.0)])
def test_the_padding_is_what_the_weights_grew_by(shape, grew):
    """Against vLLM's own "Model loading took", less the files."""
    assert expert_padding_bytes(shape) / GIB == pytest.approx(grew, abs=0.25)


def test_a_rank_pads_its_own_slice():
    """Split over two GPUs, gpt-oss's 1440-wide half rounds up to 1536, so a
    rank pays more than half of the padding one GPU does."""
    two = dataclasses.replace(make_plan(node_ids=["a", "b"]), tensor_parallel=2)
    per_rank = expert_padding_bytes(OSS_120B, two) / GIB
    assert per_rank == pytest.approx(56.74 / 2 * (1536 / 1440 * 3072 / 2880 - 1), abs=0.01)
    staged = dataclasses.replace(two, tensor_parallel=1, pipeline_parallel=2)
    assert expert_padding_bytes(OSS_120B, staged) == pytest.approx(expert_padding_bytes(OSS_120B) / 2, abs=2)


def test_another_engine_is_not_charged_vllms_setup():
    assert expert_setup_bytes(MOE, fx.WS_3090, "sglang") == 0
    assert check(MOE, fx.WS_3090, runtime="sglang").breakdown.framework_overhead == GIB


@pytest.mark.parametrize("node", [fx.SPARK_01, fx.WS_3090], ids=["gb10", "3090"])
@pytest.mark.parametrize("runtime", ["vllm", "llama.cpp"])
def test_the_searches_charge_it_once(node, runtime):
    plan = make_plan(node_ids=[node.node_id])
    calc = FitCalculator()
    best = calc.max_context(MOE, plan, [node], 4, "auto", 12 * GIB, runtime=runtime)
    ask = FitRequest(shape=MOE, context_length=best, max_concurrent_seqs=4, kv_dtype="auto",
                     plan=plan, weight_bytes=12 * GIB, runtime=runtime)
    result = calc.check(ask, [node])
    assert result.ok and result.max_context_that_fits == best
    assert (min_nodes_required(MOE, node, best, 4, "auto", None, 12 * GIB, runtime=runtime) == 1)


#: (model, GiB the engine held on the GPU, GiB the Spark gave up for it), each at
#: rest on a machine doing nothing else.
AT_REST = [
    ("openai/gpt-oss-120b", 72.92, 77.8),
    ("RedHatAI/Qwen3-Coder-Next-NVFP4", 51.28, 56.1),
    ("openai/gpt-oss-20b", 40.47, 44.7),
]


@pytest.mark.parametrize("model, held, gave_up", AT_REST)
def test_a_shared_pool_is_charged_for_what_the_gpu_does_not_count(model, held, gave_up):
    """nvidia-smi sees the engine's allocations. Its processes and the driver
    come out of the same memory on a Spark, and a plan to the last byte ended
    under the line where the machine's OOM killer acts."""
    share = host_share_bytes(fx.SPARK_01) / GIB
    assert 0 <= share - (gave_up - held) < 1


def test_only_a_shared_pool_and_only_vllm_pays_it():
    assert host_share_bytes(fx.WS_3090) == 0 == host_share_bytes(fx.SPARK_01, "sglang")
    spark, card = check(DENSE, fx.SPARK_01), check(DENSE, fx.WS_3090)
    assert spark.breakdown.framework_overhead - card.breakdown.framework_overhead == host_share_bytes(fx.SPARK_01)
    said = [w for w in spark.warnings if "GPU driver" in w]
    assert said == ["the memory figure includes 5.0 GiB for vLLM's own processes and the GPU driver, "
                    "which share one memory with the GPU on spark-01"]
    assert not [w for w in card.warnings if "GPU driver" in w]
    assert engine_bytes(MOE, fx.SPARK_01) == host_share_bytes(fx.SPARK_01) + expert_setup_bytes(MOE, fx.SPARK_01)


def test_position_tables_are_charged_to_vllm_and_not_twice_on_a_spark():
    tables = GIB // 2
    dense, moe = (dataclasses.replace(s, position_table_bytes=tables) for s in (DENSE, MOE))
    assert engine_bytes(dense, fx.WS_3090) == tables
    assert engine_bytes(dense, fx.WS_3090, "llama.cpp") == 0
    assert engine_bytes(moe, fx.WS_3090) == EXPERT_SETUP_DISCRETE + tables
    assert engine_bytes(moe, fx.SPARK_01) == engine_bytes(MOE, fx.SPARK_01)


GEMMA_GGUF = shape_of("gemma-4-31b-it", dtype="iq4_xs", total_params=30_697_345_280)


def test_an_iq_gguf_has_room_to_unpack_its_largest_matrix():
    """Gemma 4 31B at IQ4_XS was served at 18,944 tokens on a 3090 Ti with 23 MiB
    to spare, and died on its first long prompt asking for 442 MiB (2026-12-15)."""
    room = unpack_bytes(GEMMA_GGUF)
    assert room == 2 * 21504 * 5376 * 2 == 441 * 2**20
    two = dataclasses.replace(make_plan(node_ids=["a", "b"]), tensor_parallel=2)
    assert unpack_bytes(GEMMA_GGUF, plan=two) == pytest.approx(room / 2, abs=1)
    assert unpack_bytes(GEMMA_GGUF, "llama.cpp") == 0
    assert unpack_bytes(dataclasses.replace(GEMMA_GGUF, dtype="q4_k_m")) == 0


def test_the_launch_that_died_is_refused_and_says_what_it_needs():
    ask = FitRequest(
        shape=GEMMA_GGUF, context_length=18944, max_concurrent_seqs=1, kv_dtype="auto",
        plan=make_plan(node_ids=[fx.WS_3090.node_id]), weight_bytes=int(15.938 * GIB))
    room = {fx.WS_3090.node_id: int(23.255 * GIB)}
    result = FitCalculator().check(ask, [fx.WS_3090], allocatable=room)
    assert not result.ok
    assert [w for w in result.warnings if "the memory figure includes" in w] == [
        "the memory figure includes 0.4 GiB of position tables, which vLLM sizes to the model's whole "
        "window whatever context is served",
        "the memory figure includes 0.4 GiB to unpack one weight at a time: vLLM's GGUF plugin has no "
        "kernel that reads a long prompt in IQ4_XS",
    ]
    shorter = dataclasses.replace(ask, context_length=result.max_context_that_fits)
    assert FitCalculator().check(shorter, [fx.WS_3090], allocatable=room).ok


def test_a_refusal_counts_the_machines_the_search_would():
    """Each split unpacks a smaller piece, so a count that kept the refused
    plan's whole one named six machines where four hold it."""
    ask = FitRequest(
        shape=GEMMA_GGUF, context_length=139264, max_concurrent_seqs=4, kv_dtype="auto",
        plan=make_plan(node_ids=[fx.WS_3090.node_id]), weight_bytes=int(15.938 * GIB))
    least = min_nodes_required(GEMMA_GGUF, fx.WS_3090, 139264, 4, "auto", None, ask.weight_bytes)
    reason = FitCalculator().check(ask, [fx.WS_3090]).reason
    assert least > 1 and f"{least} nodes" in reason


@pytest.mark.parametrize("field", ["position_table_bytes", "intermediate_size"])
def test_a_stored_negative_never_lowers_the_charge(field):
    assert unpack_bytes(dataclasses.replace(GEMMA_GGUF, **{field: -10**6})) > 0
    assert engine_bytes(dataclasses.replace(GEMMA_GGUF, **{field: -10**12}), fx.WS_3090) >= 441 * 2**20


GEMMA3 = shape_of("gemma-3-27b", dtype="q4_k_m", total_params=27_432_406_640)


@pytest.mark.parametrize("card, both_ways, kv_dtype, pays", [
    ("8.6", False, "bf16", False),
    ("8.6", True, "bf16", True),   # Gemma 3 with images, on the 3090 it died on
    ("8.6", False, "fp8", True),
    ("9.0", True, "fp8", False),   # its FlashAttention does both
    ("10.0", False, "bf16", True),
    ("12.1", False, "bf16", False),
    ("12.1", False, "fp8", True),
])
def test_the_attention_workspace_is_charged_where_vllm_runs_that_kernel(card, both_ways, kv_dtype, pays):
    shape = dataclasses.replace(DENSE, bidirectional_images=both_ways)
    node = dataclasses.replace(fx.WS_3090, compute_capability=card)
    assert workspace_bytes(shape, node, "vllm", kv_dtype) == (394 * 2**20 if pays else 0)
    assert workspace_bytes(shape, node, "llama.cpp", kv_dtype) == 0


def test_gemma4_never_runs_on_the_kernel_that_needs_it():
    # Both builds logged "heterogeneous head dimensions ... forcing TRITON_ATTN".
    shape = shape_of("gemma-4-31b-it-awq")
    assert shape.bidirectional_images and workspace_bytes(shape, fx.WS_3090) == 0


def test_an_expert_model_is_not_charged_the_workspace_twice():
    # Nemotron 3 Nano, 8,192 x 11 on a 3090 Ti: 21.26 GiB held of 23.24 charged.
    assert workspace_bytes(MOE, fx.WS_3090, "vllm", "fp8") == 0


def test_the_workspace_grows_with_a_large_chunk():
    # 512 MiB held at 8,192 tokens over 32 heads of 128 (3090 Ti, 2026-12-15).
    assert workspace_bytes(GEMMA3, fx.WS_3090, chunk_tokens=8192) == 512 * 2**20


@pytest.mark.parametrize("name, mib", [("gemma-3-27b", 359.0), ("minicpm5-2b", 105.0)])
def test_reading_a_chunk_of_prompt_is_charged_what_it_took(name, mib):
    """It was sized off the hidden width alone, 252 MiB for Gemma 3's 359."""
    shape = shape_of(name)
    scratch = activation_bytes(shape, 1, 4096) - shape.vocab_size * 4
    assert mib * 0.99 <= scratch / 2**20 <= mib * 1.02


def test_gemma3_with_the_pool_it_died_with_is_still_over():
    """23.09 GiB charged at 4,096 tokens x 2; the engine took the whole 23.55.
    Its pool held a prefill share for each sequence. The one launched now holds
    one share, 1.4 GiB less, and that is what makes room."""
    budget = int(23.255 * GIB)
    at = lambda seqs: FitCalculator().check(FitRequest(  # noqa: E731
        shape=GEMMA3, context_length=4096, max_concurrent_seqs=seqs, kv_dtype="auto",
        plan=make_plan(node_ids=[fx.WS_3090.node_id]), weight_bytes=int(17.199 * GIB),
    ), [fx.WS_3090], allocatable={fx.WS_3090.node_id: budget})
    now = at(2)
    died_with = 2 * at(1).breakdown.kv_cache
    assert now.breakdown.total - now.breakdown.kv_cache + died_with > budget
    assert now.ok and died_with - now.breakdown.kv_cache > 1.3 * GIB
    assert not at(4).ok
    assert ("the memory figure includes 0.4 GiB for the attention kernel vLLM uses for this launch on "
            f"{fx.WS_3090.node_id}") in now.warnings


BIG_CARD = dataclasses.replace(
    fx.WS_3090, node_id="pro6000", gpu_name="NVIDIA RTX PRO 6000", compute_capability="12.0",
    total_memory=96 * 2**30, addressable_memory=96 * 2**30)


@pytest.mark.parametrize("card, gib, step", [
    (fx.WS_3090, 24, 2048), (BIG_CARD, 96, 8192), (BIG_CARD, 180, 16384),
    (dataclasses.replace(BIG_CARD, gpu_name="NVIDIA A100-SXM4-80GB"), 80, 2048),
    (dataclasses.replace(BIG_CARD, compute_capability="12.1"), 128, 2048),
])
def test_the_prefill_step_is_the_one_vllm_picks_for_the_card(card, gib, step):
    card = dataclasses.replace(card, total_memory=gib * 2**30)
    assert prefill_chunk(card) == step
    assert prefill_chunk(card, stated=512) == 512
    assert prefill_chunk(card, "llama.cpp") == 2048


def test_a_larger_step_is_charged_without_being_stated():
    shape = dataclasses.replace(GEMMA3, bidirectional_images=False)
    heads = shape.num_attention_heads * shape.effective_head_dim
    assert workspace_bytes(shape, BIG_CARD, kv_dtype="fp8") == 8192 * heads * 16


def test_tensor_parallel_shares_the_workspace():
    whole = workspace_bytes(GEMMA3, fx.WS_3090, chunk_tokens=32768)
    split = make_plan(node_ids=[fx.WS_3090.node_id], tp=2)
    assert workspace_bytes(GEMMA3, fx.WS_3090, chunk_tokens=32768, plan=split) == whole // 2


def test_the_card_with_least_to_spare_decides_not_the_smallest():
    """The sm90 card has 64 MiB less, and the 3090 needs a 394 MiB workspace
    that sm90 kernels do without. Each holds a rank."""
    smaller = dataclasses.replace(
        fx.WS_3090, node_id="sm90", gpu_name="an sm90 card", compute_capability="9.0",
        addressable_memory=fx.WS_3090.addressable_memory - 64 * 2**20)
    pair = [smaller, fx.WS_3090]
    plan = dataclasses.replace(fx.pp2_plan([n.node_id for n in pair]), pipeline_parallel=2)
    calc = FitCalculator()
    both = calc.max_context(GEMMA3, plan, pair, 1, "auto")
    alone = calc.max_context(GEMMA3, plan, [fx.WS_3090], 1, "auto")
    assert both == alone < calc.max_context(GEMMA3, plan, [smaller], 1, "auto")
    req = FitRequest(GEMMA3, both, 1, "auto", plan)
    result = calc.check(req, pair)
    assert result.verdict is Verdict.FITS and any(fx.WS_3090.node_id in w for w in result.warnings)
    assert calc.check(dataclasses.replace(req, context_length=both + 4096), pair).verdict is Verdict.WONT_FIT


def test_one_prefill_step_is_charged_on_every_card():
    """vLLM picks it off the head's card: a 3090 beside a 96 GiB card reads
    8,192 tokens at a time too, and was approved 1.4 GiB over."""
    pair = [BIG_CARD, fx.WS_3090]
    plan = dataclasses.replace(fx.pp2_plan([n.node_id for n in pair]), pipeline_parallel=2)
    calc = FitCalculator()
    for ctx in (8192, 32768):
        req = FitRequest(GEMMA3, ctx, 4, "fp8", plan)
        assert calc.check(req, pair).breakdown == calc.check(
            dataclasses.replace(req, chunk_tokens=8192), pair).breakdown
    best = calc.max_context(GEMMA3, plan, pair, 4, "fp8")
    assert calc.check(FitRequest(GEMMA3, 4096, 4, "fp8", plan), pair).max_context_that_fits == best


def test_an_fp8_cache_is_offered_only_where_its_workspace_fits_too():
    calc, offered = FitCalculator(), 0
    for gib in range(10, 22):
        for ctx in (16384, 32768, 65536):
            req = FitRequest(DENSE, ctx, 2, "bf16", make_plan(node_ids=[fx.WS_3090.node_id]), weight_bytes=gib * GIB)
            if "which fits" in calc.check(req, [fx.WS_3090]).reason:
                offered += 1
                assert calc.check(dataclasses.replace(req, kv_dtype="fp8"), [fx.WS_3090]).verdict is not Verdict.WONT_FIT
    assert offered


def test_a_quantization_is_offered_only_where_its_padding_fits_too():
    """vLLM pads an expert to its kernel's tile: gpt-oss-120b was told to
    requantize to nvfp4 and then refused over 2 GiB of it."""
    moe, calc, offered = dataclasses.replace(fx.GPT_OSS_120B, dtype="bf16"), FitCalculator(), 0
    plan = make_plan(node_ids=[BIG_CARD.node_id])
    for gib in range(58, 84):
        room = dict(allocatable={BIG_CARD.node_id: gib * GIB})
        said = re.search(r"equantize to (\w+) \(", calc.check(FitRequest(moe, 4096, 1, "auto", plan), [BIG_CARD], **room).reason)
        if said:
            offered += 1
            assert calc.check(FitRequest(dataclasses.replace(moe, dtype=said[1]), 4096, 1, "auto", plan),
                              [BIG_CARD], **room).verdict is not Verdict.WONT_FIT, (gib, said[1])
    assert offered
