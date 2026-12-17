"""The KV precision a checkpoint declares, and who honours it (`fit/kv.py`,
`resolver/quant_detect.py`).

vLLM stores an fp8 cache for a ModelOpt checkpoint that asks for one whenever
the launch leaves the KV dtype on auto. Nemotron 3 Nano and Super do, and were
planned at up to twice the cache the engine took (beds, 2026-12-15).
"""

from __future__ import annotations

import pytest

from backend.contracts import FitRequest, ModelShape
from backend.models.fit import FitCalculator
from backend.models.fit.capacity import at_dtype
from backend.models.resolver.quant_detect import declared_kv_cache_dtype
from tests.fixtures import SPARK_01, single_node_plan

def _declares_fp8():
    shape = ModelShape(
        model_id="x/nvfp4", num_layers=32, hidden_size=4096, num_attention_heads=32,
        num_kv_heads=8, vocab_size=32000, total_params=8_000_000_000, dtype="bf16",
        head_dim=128, kv_cache_dtype="fp8",
    )
    return shape


def test_auto_takes_the_checkpoints_kv_precision_on_vllm_and_says_so():
    shape = _declares_fp8()
    plan, node = single_node_plan(SPARK_01.node_id), SPARK_01
    calc = FitCalculator()

    def check(runtime, kv="auto"):
        return calc.check(FitRequest(
            shape=shape, context_length=8192, max_concurrent_seqs=4, kv_dtype=kv,
            plan=plan, runtime=runtime,
        ), [node])

    vllm, sglang = check("vllm"), check("sglang")
    assert vllm.breakdown.kv_cache == check("vllm", "fp8").breakdown.kv_cache
    assert vllm.breakdown.kv_cache * 2 == sglang.breakdown.kv_cache
    # The gateway's own default, which is what "the model's own" sends: derate
    # passes vLLM no flag for it, so it is the declared width there too.
    assert check("vllm", "fp16").breakdown.kv_cache == vllm.breakdown.kv_cache
    assert check("vllm", "fp32").breakdown.kv_cache > vllm.breakdown.kv_cache
    assert (
        "this checkpoint declares an fp8 KV cache and vLLM uses it, so the cache is "
        "charged at fp8"
    ) in vllm.warnings
    assert check("vllm", "bf16").warnings == vllm.warnings  # it gets fp8 as well, and is told
    assert not any("declares" in w for w in sglang.warnings)
    # The searches price what check() does, or they offer what it refuses.
    for runtime in ("vllm", "sglang"):
        context = calc.max_context(shape, plan, [node], 4, "auto", runtime=runtime)
        assert context == calc.max_context(
            shape, plan, [node], 4, "fp8" if runtime == "vllm" else "bf16", runtime=runtime)


@pytest.mark.parametrize("config, sidecar, expected", [
    ({"quantization_config": {"quant_method": "modelopt", "kv_cache_scheme":
        {"dynamic": False, "num_bits": 8, "type": "float"}}}, None, "fp8"),
    ({}, {"quantization": {"quant_algo": "NVFP4", "kv_cache_quant_algo": "FP8"}}, "fp8"),
    # compressed-tensors states a scheme vLLM does not take on auto.
    ({"quantization_config": {"quant_method": "compressed-tensors", "kv_cache_scheme":
        {"dynamic": False, "num_bits": 8, "type": "float"}}}, None, None),
    ({}, {"quantization": {"quant_algo": "FP8", "kv_cache_quant_algo": None}}, None),
    ({}, None, None),
])
def test_only_a_modelopt_checkpoint_sets_the_kv_precision(config, sidecar, expected):
    assert declared_kv_cache_dtype(config, sidecar) == (expected, [])


def test_a_declared_kv_precision_derate_cannot_price_is_named():
    dtype, warnings = declared_kv_cache_dtype(
        {}, {"quantization": {"quant_algo": "NVFP4", "kv_cache_quant_algo": "NVFP4"}})
    assert dtype is None
    assert warnings == [
        "the checkpoint declares a KV cache precision derate does not price "
        "(NVFP4); charged at the model's own dtype"
    ]


def test_a_rung_at_another_dtype_does_not_inherit_the_declaration():
    shape = _declares_fp8()
    assert at_dtype(shape, "bf16") is shape
    assert at_dtype(shape, "fp8").kv_cache_dtype is None
