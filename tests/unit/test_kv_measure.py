"""The engine's own KV figure: read off vLLM's log, stored, and charged.

``bench/kv_scrape.py`` reads two sentences vLLM prints about the pool derate
hands it; ``bench/engine_records.KvRecord`` keeps the figure per exact launch
shape; the fit gate charges it in place of its estimate at that context only.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.contracts import EngineOptions, FitRequest, ModelShape, ParallelismKind, ParallelismPlan
from backend.models.bench import engine_records, kv_scrape
from backend.models.deploy.manager import DeploymentManager
from backend.models.fit.calculator import FitCalculator, memory_breakdown
from backend.models.fit.charges import GateCharges
from tests import fixtures as fx

GIB = 2**30
LOG = Path(__file__).resolve().parents[1] / "Drate_infrince_data" / "engine_logs" / "vllm.log"


def plan(tp: int = 1) -> ParallelismPlan:
    return ParallelismPlan(
        kind=ParallelismKind.TENSOR if tp > 1 else ParallelismKind.SINGLE_NODE,
        tensor_parallel=tp, pipeline_parallel=1, expert_parallel=1, data_parallel=1,
        node_ids=["n1"], reason="", measured_link_gbps=0.0, rejected=[],
    )


def shape() -> ModelShape:
    return ModelShape(
        model_id="acme/m", num_layers=8, hidden_size=1024, num_attention_heads=8,
        num_kv_heads=2, vocab_size=1000, total_params=1_000_000_000, dtype="bf16",
        head_dim=128,
    )


# --- reading the log ---------------------------------------------------------


def test_the_captured_vllm_line_is_read():
    line = next(l for l in LOG.read_text().splitlines() if "GPU KV cache size" in l)
    reading = kv_scrape.read_line(line)
    assert reading == kv_scrape.KvReading(context=2048, tokens=6304, max_concurrency=3.08)
    assert kv_scrape.bytes_per_sequence(reading, 3 * GIB) == int(3 * GIB / 3.08)


def test_a_refusal_states_what_one_sequence_needs():
    reading = kv_scrape.read_line(
        "ValueError: To serve at least one request with the model's max seq len "
        "(8192), 1.37 GiB KV cache is needed, which is larger than the available "
        "KV cache memory (1.17 GiB). Based on the available memory..."
    )
    assert reading.refused and reading.context == 8192
    assert kv_scrape.bytes_per_sequence(reading, 0) == int(1.37 * GIB)


def test_other_lines_are_not_readings():
    assert kv_scrape.read_line("INFO Using LBNHC KV cache layout.") is None
    assert kv_scrape.read_line("Available KV cache memory: 12.34 GiB") is None


# --- the record --------------------------------------------------------------


def record(**over) -> engine_records.KvRecord:
    fields = dict(
        model_id="acme/m", runtime="vllm", runtime_version="0.35.0", kv_dtype="auto",
        context=8192, tensor_parallel=1, pipeline_parallel=1,
        measured_seq_bytes=300 * 2**20, estimated_seq_bytes=256 * 2**20,
        pool_bytes=GIB, tokens=27000, max_concurrency=3.3, refused=False,
        deployment_id="d-1", measured_at=1.0, gpu_name="NVIDIA GB10", chunk_tokens=2048,
    )
    fields.update(over)
    return engine_records.KvRecord(**fields)


def test_a_record_matches_only_its_exact_shape(tmp_path):
    engine_records.save_kv(record(), directory=tmp_path)
    key = dict(runtime="vllm", runtime_version="0.35.0", kv_dtype="auto", context=8192,
               tensor_parallel=1, pipeline_parallel=1, gpu_name="NVIDIA GB10", chunk_tokens=2048,
               directory=tmp_path)
    assert engine_records.matching_kv("acme/m", **key) == record()
    for change in ({"runtime_version": "0.36.0"}, {"kv_dtype": "fp8"}, {"gpu_name": "NVIDIA H100"},
                   {"tensor_parallel": 2}, {"chunk_tokens": 32768}, {"prefix_caching": "off"}, {"text_only": True}):
        assert engine_records.matching_kv("acme/m", **{**key, **change}) is None
    # Another context is the caller's to bound by, and the nearest one is given.
    engine_records.save_kv(record(context=65536), directory=tmp_path)
    assert [engine_records.matching_kv("acme/m", **{**key, "context": c}).context
            for c in (4096, 8192, 60000)] == [8192, 8192, 65536]
    assert round(record().ratio, 3) == round(300 / 256, 3)


def note(tmp_path, monkeypatch, line, **over):
    """What one log line of a launch at 8,192 tokens on a GB10 leaves on disk."""
    monkeypatch.setattr(engine_records, "kv_records_dir", lambda: tmp_path)
    monkeypatch.setattr(kv_scrape, "engine_version", lambda runtime, image=None: "0.35.0")
    deployment = SimpleNamespace(**{**dict(
        runtime="vllm", image=None, speculative=None, shape=shape(), kv_dtype=None, context_length=8192,
        speculative_tokens=0, extra_args=(), custom_command=(), engine_options=EngineOptions(),
        plan=plan(), max_concurrent_seqs=4, deployment_id="d-7",
        fit=SimpleNamespace(breakdown=SimpleNamespace(kv_cache=4 * 256 * 2**20)),
    ), **over})
    manager = SimpleNamespace(
        _launch_kv_cache_bytes=lambda r: 2 * GIB,
        registry=SimpleNamespace(get_node=lambda _id: SimpleNamespace(profile=fx.SPARK_01)))
    DeploymentManager._note_kv(manager, SimpleNamespace(deployment=deployment), line)
    return engine_records.load_kv_all(directory=tmp_path)


#: One sequence of `shape()` at 8,192 tokens, by hand.
ESTIMATE = 8 * 8192 * 2 * 2 * 128 * 2
POOL = "GPU KV cache size: 40,000 tokens, Maximum concurrency for {} tokens per request: {}x"


def test_the_launch_log_writes_a_record(tmp_path, monkeypatch):
    saved = note(tmp_path, monkeypatch, "INFO [kv_cache_utils.py:2312] " + POOL.format("8,192", "16.00"))
    assert [(r.model_id, r.context, r.measured_seq_bytes, r.estimated_seq_bytes, r.kv_dtype, r.gpu_name,
             r.chunk_tokens) for r in saved] == [
        ("acme/m", 8192, GIB // 8, ESTIMATE, "auto", fx.SPARK_01.gpu_name, 2048)]


@pytest.mark.parametrize("line", [
    POOL.format("4,096", "4.00"),          # not the context that was launched
    POOL.format("8,192", "99999999"),      # 21 bytes a sequence
    POOL.format("8,192", "0.000001"),      # two petabytes of one
    POOL.format("9" * 400, "1.0"),         # a context no float holds
    "max seq len (8192), " + "9" * 400 + " GiB KV cache is needed, which is larger than the available "
    "KV cache memory (1.17 GiB)",
])
def test_a_line_the_engine_did_not_write_leaves_no_record(tmp_path, monkeypatch, line):
    """A log also prints text the model's repository chose."""
    assert note(tmp_path, monkeypatch, line) == []


def test_relaunches_cannot_walk_the_figure_down(tmp_path, monkeypatch):
    """Compared with what the last launch was charged, which was the last
    record, each could be 0.45 of the one before: 2.5 GiB fell to nothing
    in six. It is compared with derate's own arithmetic."""
    charged = 4 * int(0.5 * ESTIMATE)
    (saved,) = note(tmp_path, monkeypatch, POOL.format("8,192", f"{2 * GIB / (0.5 * ESTIMATE):.2f}"))
    assert saved.estimated_seq_bytes == ESTIMATE
    fit = SimpleNamespace(breakdown=SimpleNamespace(kv_cache=charged))
    assert note(tmp_path, monkeypatch, POOL.format("8,192", f"{2 * GIB / (0.1 * ESTIMATE):.2f}"), fit=fit) == [saved]
    # Nor is one read back that could not have been written.
    engine_records.save_kv(record(measured_seq_bytes=2**20), directory=tmp_path)
    key = dict(runtime="vllm", runtime_version="0.35.0", kv_dtype="auto", context=8192, tensor_parallel=1,
               pipeline_parallel=1, gpu_name="NVIDIA GB10", chunk_tokens=2048, directory=tmp_path)
    assert engine_records.matching_kv("acme/m", **key) is None


def test_two_models_never_share_a_file():
    names = {record(model_id=m).filename() for m in ("org/x-y", "org-x/y", "org/" + "x" * 300, "org/" + "x" * 301)}
    assert len(names) == 4 and all(len(n) < 255 and "/" not in n for n in names)


def test_one_damaged_record_does_not_hide_the_others(tmp_path):
    engine_records.save_kv(record(), directory=tmp_path)
    engine_records.save_kv(record(model_id="evil/m", context=10**400), directory=tmp_path)
    assert engine_records.load_kv_all(directory=tmp_path) == [record()]


def test_a_gb10_figure_is_not_charged_on_another_card(tmp_path, monkeypatch):
    """Olmo 3 7B's 7.01 GiB from a GB10 replaced an H100's 11.51, which reads
    prompts 8,192 tokens at a time, and the verdict was "fits"."""
    from backend.serving.gateway import internal_api

    h100 = replace(fx.WS_3090, node_id="h100", gpu_name="NVIDIA H100 80GB HBM3", gpu_count=1, gpus=(),
                   total_memory=80 * GIB, compute_capability="9.0")
    monkeypatch.setattr(engine_records, "kv_records_dir", lambda: tmp_path)
    engine_records.save_kv(record(**kv_scrape.launch_key(EngineOptions(), "vllm", [fx.SPARK_01])))
    ask = lambda node, **options: internal_api._measured_kv(  # noqa: E731
        "acme/m", "vllm", "0.35.0", "auto", 8192, replace(plan(), node_ids=[node.node_id]), [node],
        EngineOptions(**options))
    assert ask(fx.SPARK_01)["measured_kv_seq_bytes"] == record().measured_seq_bytes
    assert ask(h100) == {} and ask(fx.SPARK_01, language_model_only=True) == {}
    # The default named outright is the same launch.
    assert ask(fx.SPARK_01, max_num_batched_tokens=2048)
    # A record from before the card was kept.
    engine_records.save_kv(record(model_id="acme/old", gpu_name="", chunk_tokens=0))
    assert engine_records.matching_kv(
        "acme/old", runtime="vllm", runtime_version="0.35.0", kv_dtype="auto", context=8192, tensor_parallel=1,
        pipeline_parallel=1, gpu_name="", chunk_tokens=0) is None


def test_a_plan_asks_for_the_version_of_the_image_it_would_run(monkeypatch):
    """The launch files its record under its own image's version."""
    monkeypatch.setattr(kv_scrape, "engine_version", lambda runtime, image=None: f"{runtime}@{image}")
    adapter = SimpleNamespace(image_for=lambda runtime, nodes: f"img-{nodes[0]}")
    assert kv_scrape.launch_version(adapter, "vllm", ["n1"]) == "vllm@img-n1"
    assert kv_scrape.launch_version(None, "vllm", ["n1"]) == "vllm@None"


def test_the_plans_default_and_the_stored_none_are_one_key():
    """The plan carries the gateway's default "fp16", the stored deployment
    None; both launch with no --kv-cache-dtype, so both are "auto". Keyed on
    the request instead, MiniCPM5-2B's first measurement on the bed never
    matched the re-plan that followed it."""
    assert kv_scrape.kv_key("fp16") == kv_scrape.kv_key(None) == kv_scrape.kv_key("auto") == "auto"
    assert kv_scrape.kv_key("fp8") == "fp8"
    assert kv_scrape.kv_key("int3") is None


@pytest.mark.parametrize("over", [
    {"speculative": object()}, {"speculative_tokens": 3},
    {"extra_args": ("--kv-cache-memory-bytes", "64424509440")}, {"custom_command": ("vllm", "serve")},
])
def test_a_pool_derate_did_not_size_is_not_recorded(tmp_path, monkeypatch, over):
    """Dividing derate's intended pool by the count of an engine whose operator
    sized it filed MiniCPM5's 1.3 GiB sequence as 30 MiB, and the next plan
    charged that."""
    assert note(tmp_path, monkeypatch, POOL.format("8,192", "4.00"), **over) == []


# --- what the gate charges ---------------------------------------------------


def test_a_measurement_replaces_the_estimate_and_says_so():
    estimate, _ = memory_breakdown(shape(), plan(), 8192, 4, "auto")
    measured, warnings = memory_breakdown(
        shape(), plan(), 8192, 4, "auto",
        measured_kv_seq_bytes=300 * 2**20, measured_kv_context=8192, measured_kv_source="vllm 0.35.0 (d-1)",
    )
    assert measured.kv_cache == 4 * 300 * 2**20
    assert estimate.kv_cache == 4 * 8 * 8192 * 2 * 2 * 128 * 2
    assert (
        "KV cache measured 0.3 GiB a sequence at 8,192 tokens on vllm 0.35.0 "
        "(d-1); charged that instead of the 0.1 GiB estimate"
    ) in warnings


def test_elsewhere_a_measurement_bounds_the_estimate_and_raises_it():
    """A longer sequence holds at least what a shorter one did. Ignored at
    other contexts, a refusal advised dropping to a larger one, and derate's
    own choice of concurrency failed its own gate."""
    calc = FitCalculator()
    charges = GateCharges(measured_kv_seq_bytes=300 * 2**20, measured_kv_context=8192,
                          measured_kv_source="vllm 0.35.0 (d-1)")
    at = FitRequest(shape=shape(), context_length=8192, max_concurrent_seqs=4, kv_dtype="auto",
                    plan=plan(), **charges.kwargs())
    off = FitRequest(shape=shape(), context_length=4096, max_concurrent_seqs=4, kv_dtype="auto",
                     plan=plan(), **charges.kwargs())
    assert calc._bill(at)[0].kv_cache == 4 * 300 * 2**20
    # The engine needed 4.7 times the estimate there, so it is taken to here: vLLM
    # had refused that launch, and the next step down was approved as it was.
    held, said = calc._bill(off)
    assert held.kv_cache == 4 * 150 * 2**20
    assert ("a launch at 8,192 tokens on vllm 0.35.0 (d-1) needed 369% more KV cache than estimated, "
            "so the estimate is raised by as much here") in said
    # What vLLM's two decimals round away is charged without a sentence.
    close = replace(off, measured_kv_seq_bytes=64 * 2**20 + 2**18)
    assert calc._bill(close)[0].kv_cache == 4 * (32 * 2**20 + 2**17)
    assert not [w for w in calc._bill(close)[1] if "than estimated" in w]
    # One that came in under the estimate says nothing about a shorter context.
    under = replace(off, measured_kv_seq_bytes=50 * 2**20)
    assert calc._bill(under)[0].kv_cache == 4 * 8 * 4096 * 2 * 2 * 128 * 2
    longer = replace(at, context_length=8448)
    assert calc._bill(longer)[0].kv_cache == 4 * 300 * 2**20 * 8448 // 8192
    node = fx.SPARK_01
    here = replace(plan(), node_ids=[node.node_id])
    for budget in (16 * GIB, 24 * GIB, 60 * GIB):
        kw = dict(allocatable={node.node_id: budget}, **charges.kwargs())
        seqs = calc.max_seqs(shape(), here, [node], 8192, "auto", 4096, **kw)
        context = calc.max_context(shape(), here, [node], seqs, "auto", **kw)
        ask = lambda n, ctx=8192: calc.check(replace(  # noqa: E731
            at, plan=here, max_concurrent_seqs=n, context_length=ctx), [node],
            allocatable={node.node_id: budget})
        assert seqs and ask(seqs).ok and not ask(seqs + 1).ok
        assert context >= 8192 and ask(seqs, context).ok
        assert ask(seqs + 1).max_context_that_fits < 8192
        assert "over 1 node" not in ask(seqs + 1).reason


def test_after_a_refusal_the_next_context_down_is_one_the_engine_would_take():
    """An engine that keeps 1.4x the estimate: each re-plan dropped one step and
    was approved on the old figure, so every relaunch failed the same way."""
    calc, node = FitCalculator(), fx.WS_3090
    here, dense = replace(plan(), node_ids=[node.node_id]), replace(shape(), num_layers=36, num_kv_heads=8)
    needs = lambda ctx: int(1.4 * memory_breakdown(dense, here, ctx, 1, "auto")[0].kv_cache)  # noqa: E731
    first = calc.max_context(dense, here, [node], 1, "auto")
    then = calc.max_context(dense, here, [node], 1, "auto", measured_kv_seq_bytes=needs(first),
                            measured_kv_context=first)
    held = calc.check(FitRequest(dense, then, 1, "auto", here, measured_kv_seq_bytes=needs(first),
                                 measured_kv_context=first), [node]).breakdown.kv_cache
    assert 0 < then < first and held >= needs(then)


@pytest.mark.parametrize("at, then, seqs", [(131072, 4096, 16), (8192, 98304, 1)])
def test_what_one_context_taught_is_right_at_one_far_from_it(at, then, seqs):
    """An engine that keeps 1.2x the estimate at any context. The whole gap from
    131,072 tokens, added at 4,096, charged six times what was needed and refused
    launches that had always run; the gap from 8,192, at 98,304, charged a
    fifth less than was needed."""
    dense, estimate = replace(shape(), num_layers=36), lambda ctx: memory_breakdown(  # noqa: E731
        replace(shape(), num_layers=36), plan(), ctx, 1, "auto")[0].kv_cache
    held, _ = memory_breakdown(dense, plan(), then, seqs, "auto", measured_kv_seq_bytes=int(1.2 * estimate(at)),
                               measured_kv_context=at)
    assert held.kv_cache == pytest.approx(1.2 * estimate(then) * seqs, rel=1e-6)


@pytest.fixture
def planner(tmp_path, monkeypatch):
    """`/api/plan` over the named machines, and a launch there that needed
    *ratio* times the estimate at *context*."""
    from fastapi.testclient import TestClient

    from backend.serving.gateway.app import create_app
    from tests.unit.test_gateway import FakeRegistry, build_deps, node_state

    monkeypatch.setattr(engine_records, "kv_records_dir", lambda: tmp_path)
    monkeypatch.setattr(kv_scrape, "engine_version", lambda runtime, image=None: "0.35.0")
    model = ModelShape(
        model_id="Qwen/Qwen3-4B", num_layers=36, hidden_size=2560, num_attention_heads=32, num_kv_heads=8,
        vocab_size=151936, total_params=4_000_000_000, dtype="bf16", head_dim=128)

    def ask(nodes, **body):
        deps = build_deps(registry=FakeRegistry([node_state(n) for n in nodes]))
        deps.fit = FitCalculator()
        deps.resolver = SimpleNamespace(resolve=lambda model_id, dtype=None: model)
        with TestClient(create_app(deps)) as client:
            reply = client.post("/api/plan", json={"model_id": model.model_id, "runtime": "vllm", **body})
        assert reply.status_code == 200, reply.text
        return reply.json()

    def measured(node, context, ratio):
        plain = memory_breakdown(model, plan(), context, 1, "auto")[0].kv_cache
        engine_records.save_kv(record(
            model_id=model.model_id, context=context, measured_seq_bytes=int(ratio * plain), estimated_seq_bytes=plain,
            **kv_scrape.launch_key(EngineOptions(), "vllm", [node])))

    return ask, measured


def test_the_planner_sizes_on_what_was_measured(planner):
    """It chose one machine, "the fewest GPUs that hold this model", and the gate
    charged what that machine had measured and refused it where two would do."""
    ask, measured = planner
    pair = [fx.WS_3090, replace(fx.WS_3090, node_id="ws2")]
    asked = dict(context=8192, concurrency=8)
    assert len(ask(pair, **asked)["plan"]["node_ids"]) == 1
    measured(fx.WS_3090, 8192, 2.0)
    assert ask(pair[:1], **asked)["fit"]["verdict"] == "wont_fit"
    found = ask(pair, **asked)
    assert len(found["plan"]["node_ids"]) == 2 and found["fit"]["verdict"] != "wont_fit"


def test_a_record_at_the_context_derate_ends_up_choosing_is_used(planner):
    """The choice moved once, for the nearest record, and the one taken exactly
    where it landed was not asked for."""
    ask, measured = planner
    at = 4096
    for ratio, lands in ((1.3, 3072), (2.0, 2048), (2.6, 1536)):
        measured(fx.WS_3090, at, ratio)
        found = ask([fx.WS_3090], concurrency=24)
        assert found["context"] == lands and found["fit"]["verdict"] != "wont_fit"
        assert (f"a launch at {at:,} tokens on vllm 0.35.0 (d-1) needed {ratio - 1:.0%} more KV cache than estimated"
                in str(found["fit"]["warnings"]))
        at = lands


def test_the_machines_a_refusal_asks_for_are_machines_not_ranks():
    box = fx.TWO_5090
    req = FitRequest(shape(), 8192, 1, "auto", replace(plan(), node_ids=[box.node_id]),
                     measured_kv_seq_bytes=GIB, measured_kv_context=8192)
    assert FitCalculator()._nodes_phrase(req, box) == "1 node"  # its second card
    assert FitCalculator()._nodes_phrase(req, fx.WS_3090) == "2 nodes"
