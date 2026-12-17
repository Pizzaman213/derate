"""ds4 in the gate: charged what it was measured to take, refused past it."""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest

from backend.contracts import FitRequest, Verdict
from backend.models.Drate_infrince import flags
from backend.models.Drate_infrince.command import render
from backend.models.Drate_infrince.engines import ENGINES
from backend.models.fit import proved
from backend.models.fit.calculator import FitCalculator
from backend.models.fit.capacity import largest_runnable
from backend.models.fit.charges import GateCharges
from backend.models.planner import Ask, place
from backend.models.resolver import gguf, support
from tests import fixtures as fx
from tests.unit.fakes import launch_ctx
from tests.unit.resolver_fixtures import write_gguf
from tests.unit.test_fit import make_plan

GIB = 2**30
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SPEC = ENGINES["ds4"]
FLASH, GLM, QWEN = (next(m for m in SPEC.proved if word in m.model_id)
                    for word in ("DeepSeek-V4-Flash", "GLM-5.3-Flash", "Qwen3.8-Flash"))
SPARK = dataclasses.replace(fx.SPARK_01, gpu_name=FLASH.gpu_name)


def shape(model=FLASH):
    return dataclasses.replace(fx.LLAMA_3_3_70B, model_id=model.model_id)


def check(model=FLASH, context=65536, seqs=1, free=110 * GIB, node=SPARK):
    plan = make_plan(node_ids=[node.node_id])
    req = FitRequest(shape(model), context, seqs, "auto", plan, runtime="ds4")
    return FitCalculator().check(req, [node], allocatable={node.node_id: free})


def test_the_charge_is_the_smallest_run_that_covers_the_request():
    assert [FLASH.charge(c, n) / GIB for c, n in ((4096, 1), (8192, 1), (8193, 1), (65537, 1), (8192, 2))] == [
        pytest.approx(g) for g in (96.1, 96.1, 99.1, 99.1, 99.9)]
    assert FLASH.charge(131073, 1) is None and FLASH.charge(65537, 2) is None and FLASH.charge(1, 3) is None


def test_a_plan_says_what_was_measured():
    fit = check(free=102 * GIB)
    assert fit.verdict is Verdict.FITS and fit.breakdown.total == int(99.1 * GIB)
    assert fit.reason == (
        f"Fits: ds4 took 99.1 GiB at its highest with this file, measured on 2026-12-16, and {SPARK.node_id} "
        "can give it 102.0 GiB right now, 2.9 GiB more. Measured decode about 21 tok/s with every function off. Proved up to 131072 "
        "tokens for 1 user and 65536 tokens for 2 users.")
    assert fit.decode_measured and fit.predicted_decode_tps == 21


def test_past_the_last_run_is_refused_and_names_what_works():
    fit = check(context=200_000)
    assert fit.verdict is Verdict.WONT_FIT and fit.limiting_term == "context"
    assert fit.reason.endswith("nobody has measured 200000 tokens for 1. Lower the context to 131072.")
    assert check(context=131072).verdict is Verdict.FITS
    two = check(context=131072, seqs=2)
    assert two.reason.endswith("nobody has measured 131072 tokens for 2. Lower the context to 65536, "
                               "or lower the users to 1.")
    assert check(context=8192, seqs=3).reason.endswith("Lower the users to 2.")


def test_a_machine_short_of_memory_is_told_how_much_to_free():
    short = check(context=131072, free=98 * GIB)
    assert short.verdict is Verdict.WONT_FIT
    assert short.reason.endswith(f"Lower the context to 8192, or free 1.1 GiB on {SPARK.node_id}.")
    assert check(context=8192, free=98 * GIB).ok
    # Nothing fits, so a shorter context alone is not offered: the figure is
    # for the context asked, and the smaller one comes with its own.
    none = check(context=131072, free=90 * GIB)
    assert none.reason.endswith(f"Free 9.1 GiB on {SPARK.node_id}, or free 6.1 GiB and lower the context to 8192, "
                                "or choose a smaller model.")
    assert none.breakdown.total == int(99.1 * GIB)
    # No run covers the context either: both, not one or the other.
    assert f"Free 6.1 GiB on {SPARK.node_id} and lower the context to 8192" in check(
        context=1_048_576, free=90 * GIB).reason


@pytest.mark.parametrize("model", [FLASH, GLM, QWEN])
def test_every_fix_a_refusal_names_is_one_the_gate_accepts(model):
    for free in (40, 90, 97, 98.2, 103, 120):
        for context in (4096, 8192, 65536, 131072, 262144):
            for seqs in (1, 2, 5):
                fit = check(model, context, seqs, round(free * GIB))
                if fit.ok:
                    continue
                for fix in re.split(r", or ", fit.reason.split(". ")[-1].rstrip(".")):
                    if "smaller model" in fix:
                        continue
                    fix = fix.lower()
                    c = re.search(r"context to (\d+)", fix)
                    u = re.search(r"users to (\d+)", fix)
                    more = re.search(r"free ([\d.]+) gib", fix)
                    assert (not c or int(c[1]) < context) and (not u or int(u[1]) < seqs), fit.reason
                    again = check(model, int(c[1]) if c else context, int(u[1]) if u else seqs,
                                  round((free + (float(more[1]) if more else 0)) * GIB))
                    assert again.ok, (model.model_id, free, context, seqs, fix, fit.reason)


def test_fewer_users_are_offered_where_a_shorter_context_is_no_help():
    fit = check(seqs=2, free=int(99.5 * GIB))
    assert fit.reason.endswith(f"Lower the users to 1, or free 0.4 GiB on {SPARK.node_id}.")
    assert check(seqs=1, free=int(99.5 * GIB)).ok


def test_a_model_read_from_disk_says_so():
    fit = check(QWEN)
    assert any("95.0 GiB of this file is read from disk" in w for w in fit.warnings)
    assert fit.breakdown.weights == QWEN.file_bytes - 95 * GIB
    assert not any("read from disk" in w for w in check().warnings)


def test_another_gpu_is_refused_by_name():
    fit = check(node=fx.WS_3090)
    assert fit.verdict is Verdict.WONT_FIT
    assert f"measured with this file on {FLASH.gpu_name} only, and {fx.WS_3090.node_id} has" in fit.reason


def test_the_searches_agree_with_check():
    gate, plan = FitCalculator(), make_plan(node_ids=[SPARK.node_id])
    for free in (90, 97, 98, 100, 110):
        kw = dict(allocatable={SPARK.node_id: free * GIB}, runtime="ds4")
        for seqs in (1, 2):
            longest = gate.max_context(shape(), plan, [SPARK], seqs, "auto", **kw)
            assert (longest > 0) == check(context=8192, seqs=seqs, free=free * GIB).ok
            assert not longest or check(context=longest, seqs=seqs, free=free * GIB).ok
        most = gate.max_seqs(shape(), plan, [SPARK], 8192, "auto", 16, **kw)
        assert not most or check(context=8192, seqs=most, free=free * GIB).ok


def test_only_the_proved_files_are_supported_and_the_refusal_says_where_they_are():
    ok = support.evaluate_runtime("ds4", ("deepseek4",), "iq2_xxs", model_id=FLASH.model_id)
    assert ok.ok
    other = support.evaluate_runtime("ds4", ("deepseek4",), "iq2_xxs", model_id="unsloth/x-GGUF/x-Q2_K.gguf")
    assert not other.ok and "antirez/deepseek-v4-gguf" in other.reason
    # Unasked, it is not said about every other model on the screen.
    verdict = support.build_verdict(("LlamaForCausalLM",), "bf16", model_id="meta-llama/x")
    assert not [line for line in support.why_not(verdict) if line.startswith("ds4")]


def test_a_split_is_refused_without_claiming_no_other_engine_loads_it():
    said = flags.sharding_refusal("ds4", 2, 1)
    assert "tensor parallel 2" in said and said.endswith("a runtime that shards, if one loads this file.")


def test_a_default_context_is_never_one_nobody_measured():
    assert proved.window("ds4", shape(), 1_048_576, 1) == 131072
    assert proved.window("ds4", shape(), 1_048_576, 2) == 65536
    assert proved.window("ds4", shape(), 8192, 1) == 8192
    assert proved.window("vllm", shape(), 1_048_576, 1) == 1_048_576


def test_a_file_that_declares_no_type_is_labelled_by_what_it_holds(tmp_path):
    path = tmp_path / "GLM-5.3-Flash-Q2.gguf"
    write_gguf(path, {"general.architecture": "glm5-next"},
               [("a.weight", (256, 1024), 16), ("b.weight", (256, 64), 8), ("c.weight", (64,), 0)])
    header = gguf.read_gguf_file(str(path))
    assert gguf.dominant_file_type(header) is None
    assert gguf.dominant_tensor_type(header) == "iq2_xxs"


def test_the_rows_are_of_the_commit_the_image_is_built_from():
    """A measurement belongs to the ds4 it was taken on, and `--prove` writes
    which. Bumping `DS4_REF` fails here until every row is proved again."""
    root = Path(__file__).parents[2]
    rows = json.loads((root / "derate/core/backend/models/Drate_infrince/engines/ds4/models.json").read_text())
    pinned = re.search(r"^ARG DS4_REF=(\w+)$", (root / "docker/ds4.Dockerfile").read_text(), re.M).group(1)
    assert {row["target"]: row["commit"] for row in rows["models"]} == {r["target"]: pinned for r in rows["models"]}
    for model in SPEC.proved:
        # `ds41_session_speculate` and `ds4_session_eval_speculative_argmax` skip the
        # draft under `--quality`, with no line in the log. A row proved again has to keep it.
        drafting = model.function("drafting")
        assert ("--dspark" in dict(drafting.args).get("on", ())) == ("exact_math" in dict(drafting.not_with))
        # It left answers as fast and read a long prompt up to eight times slower,
        # which nobody had looked for.
        assert model.function("exact_math").reads
        # Nothing was said of V4.1, where the other user's answer all but stops.
        assert model.others_tps or not any(r.sessions > 1 for r in model.runs)
        assert SHA_RE.match(model.revision) and model.file_bytes and model.runs
        # More context or more users never took less: a row that says so was mismeasured.
        for a in model.runs:
            for b in model.runs:
                assert a.peak_bytes <= b.peak_bytes or a.context > b.context or a.sessions > b.sessions


@pytest.mark.parametrize(("model", "tail"), [
    (FLASH, "that hold this model."),
    (QWEN, "that hold this model. 95.0 GiB of it stays on that machine's disk and is read while it answers, "
           "which is slower than memory."),
])
def test_the_plan_says_when_part_of_the_model_stays_on_disk(model, tail):
    ask = Ask(shape=shape(model), nodes=[SPARK], runtime="ds4", kv_dtype="auto", context=8192, concurrency=1,
              allocatable={SPARK.node_id: 110 * GIB}, charges=GateCharges(runtime="ds4"))
    assert place(ask, FitCalculator()).plan.reason == f"one GPU on {SPARK.node_id}: the fewest GPUs (1 GPU) {tail}"


def test_a_header_that_keeps_the_checkpoints_own_names_is_read():
    """DeepSeek V4.1's GGUF, whose header was refused as missing its layers."""
    header = gguf.GGUFHeader(version=3, tensor_count=0, metadata={
        "general.architecture": "deepseek41", "deepseek41.num_hidden_layers": 40, "deepseek41.hidden_size": 5120,
        "deepseek41.num_attention_heads": 64, "deepseek41.num_key_value_heads": 1}, tensors=[])
    assert [header.get(k) for k in ("block_count", "embedding_length", "attention.head_count",
                                    "attention.head_count_kv", "feed_forward_length")] == [40, 5120, 64, 1, None]


def test_a_model_read_from_disk_is_launched_with_the_flags_it_was_measured_with():
    """Without them ds4 loads 152 GiB into 120, and a cache left to size itself
    takes whatever is free that day."""
    from backend.models.Drate_infrince.engines.ds4 import command

    v41 = next(m for m in SPEC.proved if "DeepSeek-V4.1" in m.model_id)
    assert v41.args == ("--ssd-streaming", "--ssd-streaming-cache-experts", "64GB")
    assert 0 < v41.disk_bytes < v41.file_bytes
    assert tuple(command.argv(launch_ctx("ds4", shape=shape(v41)), 0)[-3:]) == v41.args
    assert set(a for a in v41.args if a.startswith("--")) <= set(command.RENDERED_FLAGS)
    assert command.argv(launch_ctx("ds4", shape=shape()), 0)[-1] == "--cuda"


def test_the_list_check_names_what_moved():
    from tests.ds4_models import compare

    row = {"target": "a", "commit": "c" * 40, "repo": "o/r", "file": "a.gguf"}
    theirs = {"a": ("o/r", ("a.gguf",)), "b": ("o/r", ("b.gguf",))}
    assert compare([row], theirs, "c" * 40) == ([], ["b"])
    assert compare([row], theirs, "d" * 40)[0] == [
        "a: measured on ds4 cccccccccccc, and this image is dddddddddddd. Prove it again."]
    assert compare([row], {}, "c" * 40)[0] == ["a: ds4 no longer offers it. Remove the row."]
    assert "ds4 now loads o/r/new.gguf" in compare([row], {"a": ("o/r", ("new.gguf",))}, "c" * 40)[0][0]


@pytest.mark.parametrize("field", ["extra_args", "custom_command"])
def test_a_flag_nobody_measured_is_refused(field):
    """`--role coordinator --listen 0.0.0.0 1234` is a second port with no
    login, and `--ssd-streaming-cache-experts 100GB` is 36 GiB nobody charged."""
    flag = ("--ssd-streaming-cache-experts", "100GB")
    with pytest.raises(ValueError, match=f"takes no flags of your own.*Leave {field} empty"):
        render(launch_ctx("ds4", shape=shape(), **{field: flag}), 0)
    assert flags.own_flags_refusal("ds4", (), ()) is None
    assert flags.own_flags_refusal("vllm", flag, ()) is None


@pytest.mark.parametrize("users", [1, 2])
def test_a_peak_is_measured_with_the_command_a_launch_renders(users):
    from tests import ds4_models

    ctx = launch_ctx("ds4", shape=shape(QWEN), max_concurrent_seqs=users, served_name=ds4_models.NAME, port=ds4_models.PORT)
    ran = ds4_models.serve_command(ctx.model_path_in_container, ctx.context_length, users, QWEN.args)
    ran[ran.index("--host") + 1] = "0.0.0.0"  # the one difference: --prove has no key
    assert sorted(ran) == sorted(render(ctx, 0).argv)


@pytest.mark.parametrize("split", [dict(tp=2), dict(pp=2)])
def test_a_split_never_fits(split):
    """The plan said "TP=2: the degrees you set" and fits; the launch refused."""
    plan = dataclasses.replace(make_plan(node_ids=[SPARK.node_id]), tensor_parallel=split.get("tp", 1),
                               pipeline_parallel=split.get("pp", 1))
    fit = FitCalculator().check(FitRequest(shape(), 8192, 1, "auto", plan, runtime="ds4"), [SPARK],
                                allocatable={SPARK.node_id: 110 * GIB})
    assert fit.verdict is Verdict.WONT_FIT and "splits it over 2. Choose one machine and no split" in fit.reason


@pytest.mark.parametrize("model", SPEC.proved, ids=lambda m: m.model_id.split("/")[-1][:20])
def test_the_models_list_and_the_plan_give_one_answer(model):
    """`/api/capacity` priced every GPU row as vLLM: V4.1 "needs 4 nodes" there
    beside a plan that fits on one."""
    for free in (60, 90, 110):
        live = {SPARK.node_id: free * GIB}
        (row,), _ = largest_runnable([(shape(model), "x", model.file_bytes)], [SPARK], context=8192, max_seqs=1,
                                     kv_dtype="auto", allocatable=live)
        assert row.fits == check(model, 8192, 1, free * GIB).ok
    # A machine with no GPU has no ds4 either way.
    assert proved.serving("llamacpp", model.model_id) == "llamacpp"


def test_a_base_models_page_judges_the_file_where_the_plan_serves_it():
    """Every other row is judged at one context, up to the model's own window:
    the ds4 row said "nobody has measured 262144 tokens" beside a plan that fits."""
    from fastapi.testclient import TestClient

    from backend.models.resolver.types import QuantVariant
    from backend.serving.gateway.app import create_app
    from tests.unit.test_gateway import build_deps
    from tests.unit.test_gateway_models_api import DetailResolver

    owner, repo, name = QWEN.model_id.split("/")

    class Resolver(DetailResolver):
        def quant_variants(self, model_id):
            return [QuantVariant(dtype="iq2_xxs", label="Q2", repo_id=f"{owner}/{repo}", source="gguf_file",
                                 gguf_file=name, file_bytes=QWEN.file_bytes, launchable=True),
                    QuantVariant(dtype="bf16", label="bf16", repo_id=model_id, source="self", file_bytes=61 * GIB)]

    deps = build_deps()
    deps.resolver = Resolver()
    with TestClient(create_app(deps)) as client:
        rows = client.get("/api/models/variants?model_id=Qwen/Qwen3-30B-A3B").json()["variants"]
    row = next(r for r in rows if r["gguf_file"] == name)
    # These machines are not the GPU it was measured on, or it fits: never a context.
    assert "nobody has measured" not in (row["reason"] or ""), row["reason"]
    assert "ds4" in row["reason"]


def test_what_nobody_measured_is_not_called_a_machine_too_small():
    for context, seqs in ((200_000, 1), (8192, 3)):
        ask = Ask(shape=shape(), nodes=[SPARK], runtime="ds4", kv_dtype="auto", context=context, concurrency=seqs,
                  allocatable={SPARK.node_id: 110 * GIB}, charges=GateCharges(runtime="ds4"))
        assert place(ask, FitCalculator()).plan.reason == (
            f"one GPU on {SPARK.node_id}. Nobody has measured this model at the context and users asked for; "
            "the fit check says what to change.")
    one = dataclasses.replace(ask, context=200_000, concurrency=1, degrees={"tensor_parallel": 1})
    assert "Nobody has measured" in place(one, FitCalculator()).plan.reason  # nor when the degrees were named
    assert proved.window("ds4", shape(), 1_048_576, 3) == 131072  # not the window nobody asked about
