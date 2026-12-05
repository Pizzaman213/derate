"""The stub engine (tests/Drate_infrince_data/stub_engine) against the real
launcher's words: its startup lines through ``progress.from_runtime_log`` with
each engine's own MARKERS, and every argv the renderer emits through its
parser. A stub that drifts from either makes every UI and /v1 test run on it
lie -- a launch the UI shows loading for a reason the real engine never
prints, or a served name the gateway never asks for.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from backend.models.Drate_infrince.engines import spec_for
from backend.models.deploy import progress
from tests.Drate_infrince_data import cases

_SOURCE = Path(cases.DATA) / "stub_engine" / "derate_stub.py"
_spec = importlib.util.spec_from_file_location("derate_stub", _SOURCE)
stub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stub)


def _launch(engine: str, shards: int) -> tuple[object, object]:
    model_arg = {"vllm": ["serve", "org/m"], "sglang": ["--model-path", "org/m"],
                 "llamacpp": ["-m", "/cache/huggingface/hub/x.gguf"], "tts": ["--model", "org/m"]}[engine]
    launch = stub.Launch(engine, [*model_arg, "--port", "8100", "--ctx-size", "4096", "--parallel", "2"])
    return launch, stub.Model("/cache/huggingface/hub/x", "Arch", shards)


@pytest.mark.parametrize("engine", stub.ENGINES)
def test_a_healthy_start_reads_loading_then_starting_and_never_fatal(engine):
    markers = spec_for(engine).markers
    launch, model = _launch(engine, shards=3)
    printed: list[str] = []
    phases: list[str] = []
    fractions: set[float] = set()
    for line in [line for line, _ in stub.startup_steps(launch, model)] + stub.ready_lines(launch):
        printed.append(line)
        reading = progress.from_runtime_log("\n".join(printed), markers)
        if reading is None:
            continue
        assert not reading.fatal, (engine, line)
        if not phases or phases[-1] != reading.phase:
            phases.append(reading.phase)
        if reading.fraction is not None:
            fractions.add(round(reading.fraction, 3))
    assert phases == ["loading", "starting"], (engine, phases)
    if markers.shards_re:
        # The count is the stub's own shard count, every step of it.
        assert fractions == {0.0, 0.333, 0.667, 1.0}, (engine, fractions)


@pytest.mark.parametrize("engine", stub.ENGINES)
def test_a_death_at_load_is_read_as_fatal(engine):
    launch, _ = _launch(engine, shards=1)
    text = "\n".join(stub.fatal_steps(launch, "nothing to load"))
    reading = progress.from_runtime_log(text, spec_for(engine).markers)
    assert reading is not None and reading.fatal, engine


def test_llamacpp_prints_the_per_slot_window_it_was_given():
    launch, model = _launch("llamacpp", shards=1)
    text = "\n".join(line for line, _ in stub.startup_steps(launch, model))
    assert "n_slots = 2, n_ctx_slot = 2048" in text


def test_every_rendered_argv_is_read_for_its_served_name_port_and_model():
    expected = json.loads(Path(cases.EXPECTED).read_text())
    seen = 0
    for engine, rows in expected.items():
        binary = spec_for(engine).binary
        served_flag = "--alias" if engine == "llamacpp" else "--served-model-name"
        for sub_id, row in rows.items():
            argv = (row or {}).get("argv")
            # Some records hold a probe's argv (`/health`, a version check),
            # not a serve command; only a serve command reaches the stub.
            if not argv or tuple(argv[: len(binary)]) != binary:
                continue
            launch = stub.Launch(engine, argv[len(binary):])
            assert launch.served == argv[argv.index(served_flag) + 1], (engine, sub_id)
            assert launch.port == int(argv[argv.index("--port") + 1]), (engine, sub_id)
            model_flag = {"sglang": "--model-path", "llamacpp": "-m", "tts": "--model"}.get(engine)
            want_model = argv[argv.index(model_flag) + 1] if model_flag else argv[len(binary)]
            assert launch.model == want_model, (engine, sub_id)
            seen += 1
    assert seen > 50, seen
