"""What loading a checkpoint holds, against what serving it holds.

Gemma 4 31B on spark-26af, 2026-12-15: approved at 95.1 GiB, it used 105.7
while loading and earlyoom killed it. CUDA keeps a second copy of the
safetensors file it is reading, 46.4 GiB here, until the file closes
(models/fit/README.md has the measurement).
"""

from dataclasses import replace

import pytest

from backend.contracts import FitRequest, Verdict
from backend.models.fit import FitCalculator
from backend.models.fit.calculator import load_peak, memory_breakdown
from backend.models.fit.capacity import largest_runnable
from backend.models.resolver import weight_index
from backend.models.resolver.hf import ModelInfo
from tests import fixtures as fx

GIB = fx.GIB
#: Gemma 4 31B's figures on a dense shape: 58.3 GiB of weights, one file of 46.4.
WEIGHTS, FILE = int(58.3 * GIB), int(46.4 * GIB)
FREE = {fx.SPARK_01.node_id: 95 * GIB}
SHAPE = fx.LLAMA_3_3_70B


def _check(node=fx.SPARK_01, budget=FREE, **kw):
    kw = {"load_file_bytes": FILE, "context_length": 4096, **kw}
    return FitCalculator().check(
        FitRequest(shape=SHAPE, max_concurrent_seqs=1, kv_dtype="fp16",
                   plan=fx.single_node_plan(node.node_id), weight_bytes=WEIGHTS, **kw),
        [node], allocatable=budget)


def test_a_load_that_cannot_fit_is_refused_though_serving_would():
    assert _check(load_file_bytes=0).verdict is not Verdict.WONT_FIT
    refused = _check()
    assert refused.verdict is Verdict.WONT_FIT
    assert refused.limiting_term == "weights"
    assert refused.max_context_that_fits is None
    peak = load_peak(refused.breakdown, FILE)
    assert refused.headroom == 95 * GIB - peak < 0
    assert refused.breakdown.total < 95 * GIB
    assert refused.reason.startswith("Won't fit: loading peaks at ")
    assert "Its largest weight file is 46.4 GiB" in refused.reason
    assert "A smaller context does not change this." in refused.reason


def test_the_file_size_it_names_fits_and_a_larger_one_does_not():
    import re

    named = float(re.search(r"files of at most ([\d.]+) GiB", _check().reason).group(1))
    assert _check(load_file_bytes=int(named * GIB)).verdict is not Verdict.WONT_FIT
    assert _check(load_file_bytes=int((named + 0.2) * GIB)).verdict is Verdict.WONT_FIT


def test_loading_is_named_before_a_cache_that_is_also_too_big():
    """The context search offers nothing when the load does not fit, so the KV
    refusal would name a cause the operator cannot fix it by."""
    both = _check(context_length=131072)
    assert both.breakdown.total > 95 * GIB
    assert both.reason.startswith("Won't fit: loading peaks at ")
    assert "Serving 131072 tokens x 1 sequences would then hold" in both.reason
    assert "Serving" not in _check().reason


def test_a_peak_that_fits_is_stated_not_refused():
    fits = _check(budget={fx.SPARK_01.node_id: 112 * GIB})
    assert fits.verdict is not Verdict.WONT_FIT
    assert fits.headroom == fits.usable_per_node - fits.breakdown.total
    assert any(w.startswith("loading peaks at ") for w in fits.warnings)


def test_small_files_say_nothing():
    fits = _check(load_file_bytes=1 * GIB, context_length=32768)
    assert not any("loading peaks" in w for w in fits.warnings)


def test_a_discrete_card_does_not_pay_for_host_pages():
    big = replace(fx.WS_3090, addressable_memory=95 * GIB)
    with_file = _check(big, None, load_file_bytes=FILE)
    assert with_file == _check(big, None, load_file_bytes=0)


def test_the_peak_leaves_out_what_is_allocated_after_the_weights():
    plan = fx.single_node_plan("spark-01")
    short, long = (memory_breakdown(SHAPE, plan, ctx, 8, "fp16", weight_bytes=WEIGHTS)[0]
                   for ctx in (4096, 65536))
    assert long.total > short.total
    assert load_peak(short, FILE) == load_peak(long, FILE) == (
        short.weights + short.replicated + short.comm_buffers + short.framework_overhead + FILE)


def test_the_capacity_ladder_refuses_what_the_gate_refuses():
    shape = replace(SHAPE, dtype="bf16")
    kw = dict(context=4096, max_seqs=1, kv_dtype="fp16", allocatable=FREE, ladder=())
    rows, _ = largest_runnable([(shape, "gemma", WEIGHTS)], [fx.SPARK_01], load_files={"gemma": FILE}, **kw)
    assert not rows[0].fits and "loading peaks at" in rows[0].reason
    rows, _ = largest_runnable([(shape, "gemma", WEIGHTS)], [fx.SPARK_01], **kw)
    assert rows[0].fits


def _info(**sizes):
    return ModelInfo(model_id="a/b", sha="x", safetensors=None, gguf=None, tags=[],
                     siblings=list(sizes), file_sizes=sizes)


@pytest.mark.parametrize("sizes, index, largest", [
    ({"model-00001-of-00002.safetensors": 46, "model-00002-of-00002.safetensors": 12}, None, 46),
    # A duplicate the index does not name is never opened.
    ({"model-00001-of-00001.safetensors": 5, "gemma-2-2b-it.safetensors": 9}, None, 5),
    ({"a.safetensors": 5, "b.safetensors": 9}, {"t": "a.safetensors"}, 5),
    ({"m.gguf": 40}, None, 0),
])
def test_the_largest_file_is_one_the_runtime_opens(sizes, index, largest):
    assert weight_index.largest_file(_info(**sizes), index) == largest
