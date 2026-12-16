"""What an operator picks of an engine's own functions: refused where it was
never measured, charged what it was measured to add, and on the command line.

The model here is ds4's with made-up measurements, so no launch on a Spark
changes what these say."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from backend.contracts import FitRequest
from backend.contracts.deployment import EngineOptions
from backend.models.deploy import relaunch
from backend.models.deploy.store import _decode_engine_options
from backend.models.Drate_infrince import flags
from backend.models.Drate_infrince.command import render
from backend.models.Drate_infrince.engines import ENGINES, functions
from backend.models.Drate_infrince.engines.ds4 import command as ds4_command
from backend.models.Drate_infrince.engines.functions import ExtraFile, ProvedFunction
from backend.models.Drate_infrince.engines.spec import ProvedRun
from backend.models.fit.calculator import FitCalculator
from backend.serving.gateway.app import create_app
from backend.serving.gateway.internal_api import _parse_engine_options, _with_automatic_functions
from tests import fixtures as fx
from tests.unit.fakes import GGUF_CONTAINER_PATH, launch_ctx
from tests.unit.test_ds4 import FLASH, GIB, SPARK, shape
from tests.unit.test_fit import make_plan
from tests.unit.test_gateway import FakeBackend, FakeDeployments, RunningBackend, build_deps, make_deployment
from tests.unit.test_launcher import _launcher

DRAFT = ExtraFile("o/draft", "d.gguf", "a" * 40, 5 * GIB)
MODEL = dataclasses.replace(
    FLASH, runs=(ProvedRun(8192, 1, 96 * GIB), ProvedRun(65536, 1, 97 * GIB), ProvedRun(65536, 2, 99 * GIB)),
    args=("--ssd-streaming", "--ssd-streaming-cache-experts", "64GB"), functions=(
        ProvedFunction("drafting", extra=(("on", 6 * GIB),), args=(("on", ("--dspark", "--mtp-model", "{file}")),),
                       file=DRAFT, speeds=(("prose", 20, 28), ("code", 20, 30)),
                       not_with=(("power", "ds4 stops drafting then."),)),
        ProvedFunction("power", extra=(("80", 0),)),
        ProvedFunction("exact_sampling", extra=(("on", 0),)),
        ProvedFunction("images", why_not="ds4 reads pictures with another release of this model."),
        ProvedFunction("saved_chats", extra=(("4", 0), ("8", 0), ("16", 0))),
        ProvedFunction("expert_cache", extra=(("80", 16 * GIB),)),
    ))


@pytest.fixture(autouse=True)
def measured(monkeypatch):
    spec = dataclasses.replace(ENGINES["ds4"], proved=(MODEL,))
    monkeypatch.setitem(ENGINES, "ds4", spec)
    monkeypatch.setattr(ds4_command, "SPEC", spec)
    return spec


def refusal(users=1, **chosen) -> str | None:
    return flags.engine_options_refusal(
        EngineOptions(functions=tuple(chosen.items())), "ds4", model_id=MODEL.model_id, sessions=users)


def argv(users=1, paths=(), **chosen) -> list[str]:
    ctx = launch_ctx("ds4", shape=shape(MODEL), max_concurrent_seqs=users, function_paths=tuple(paths),
                     engine_options=EngineOptions(functions=tuple(chosen.items())))
    return list(render(ctx, 0).argv)


@pytest.mark.parametrize("chosen, users, said", [
    (dict(json_schema="on"), 1, "JSON schema cannot be turned on for ds4: ds4 ignores the schema"),
    (dict(two_machines="on"), 1, "Split over two machines cannot be turned on for ds4"),
    (dict(chat="on"), 1, "Chat is not something a ds4 launch is told"),
    (dict(expert_cache="100"), 1, "In-memory cache takes 64, 80, not '100'."),
    (dict(nonsense="on"), 1, "ds4 has no function 'nonsense'"),
    (dict(images="on"), 1, "cannot be turned on for this model on ds4: ds4 reads pictures with another release"),
    (dict(exact_math="on"), 1, "nobody has measured it with this file"),
    (dict(drafting="on"), 2, "works for one user at a time on ds4. Set the users to 1"),
    (dict(exact_sampling="on"), 1, "Keep normal randomness needs Faster replies (drafting) on as well."),
    (dict(drafting="on", power="80"), 1,
     "Faster replies (drafting) and Power limit cannot both be on for this model: ds4 stops drafting then."),
    (dict(exact_sampling="on", drafting="off"), 1, "needs Faster replies (drafting) on as well."),
])
def test_what_a_launch_cannot_have_is_refused(chosen, users, said):
    assert said in refusal(users, **chosen)


def test_what_was_measured_is_taken():
    assert refusal(drafting="on", exact_sampling="on", saved_chats="4", expert_cache="80") is None
    assert refusal(2, drafting="off", saved_chats="16") is None
    assert refusal(images="off", exact_math="off") is None
    assert refusal(drafting="on", power="100") is refusal(drafting="off", power="80") is None


@pytest.mark.parametrize("engine", [n for n in ENGINES if n != "ds4"])
def test_an_engine_with_nothing_to_pick_refuses_every_pick(engine):
    options = EngineOptions(functions=(("drafting", "on"),))
    assert "no functions to choose between" in flags.engine_options_refusal(options, engine)


def test_a_choice_is_on_the_command_line():
    path = "/cache/huggingface/hub/models--o--draft/snapshots/a/d.gguf"
    got = argv(paths=[("drafting", path)], drafting="on", exact_sampling="on", saved_chats="8", expert_cache="80")
    assert got[got.index("--mtp-model") + 1] == path and {"--dspark", "--mtp-exact-sampling"} <= set(got)
    assert got[got.index("--kv-disk-space-mb") + 1] == "8192"
    # The row's own 64 GB is replaced, not followed by a second one.
    assert got.count("--ssd-streaming-cache-experts") == 1
    assert got[got.index("--ssd-streaming-cache-experts") + 1] == "80GB"
    assert set(a for a in got if a.startswith("--")) <= set(ds4_command.RENDERED_FLAGS)
    assert argv(drafting="off") == argv()


def test_one_user_is_not_served_in_the_mode_that_never_drafts():
    """`--batched-session 1` was on every launch, so `--mtp` did nothing."""
    assert "--batched-session" not in argv(1)
    two = argv(2)
    assert two[two.index("--batched-session") + 1] == "2"


def test_saved_chats_are_apart_for_each_model_and_outlive_the_container():
    folder = argv(saved_chats="4")[argv(saved_chats="4").index("--kv-disk-dir") + 1]
    assert folder == ds4_command.chat_folder(MODEL.model_id, "0.11.0") != ds4_command.chat_folder("another", "0.11.0")
    assert folder.startswith("/cache/huggingface/derate-runtime-cache/ds4/")


def test_a_file_nobody_placed_is_refused_not_passed_on_empty():
    with pytest.raises(ValueError, match="needs a file"):
        argv(drafting="on")


def test_the_launch_fetches_the_file_at_the_commit_it_was_measured_at():
    launcher, agent = _launcher(fx.SPARK_01)
    result = launcher.launch(
        fx.single_node_plan(), shape(MODEL), "ds4", 8192, 1, served_name="m", revision=MODEL.revision,
        engine_options=EngineOptions(functions=(("drafting", "on"),)))
    asked = [call[3] for call in agent.of("POST", r"^/agent/weights$")]
    assert {"repo": DRAFT.repo, "revision": DRAFT.revision, "patterns": [DRAFT.file]}.items() <= asked[1].items()
    got = result.starts[0].argv
    assert got[got.index("--mtp-model") + 1] == GGUF_CONTAINER_PATH


def fit(free: int, context=65536, users=1, **chosen):
    spec = ENGINES["ds4"]
    extra = functions.extra_bytes(spec, MODEL.model_id, chosen.items())
    req = FitRequest(shape(MODEL), context, users, "auto", make_plan(node_ids=[SPARK.node_id]), runtime="ds4",
                     extra_replicated_bytes=extra)
    return FitCalculator().check(req, [SPARK], allocatable={SPARK.node_id: free})


def test_the_gate_charges_what_each_function_added():
    plain, both = fit(120 * GIB), fit(120 * GIB, drafting="on", expert_cache="80")
    assert both.breakdown.total - plain.breakdown.total == 22 * GIB
    assert "119.0 GiB at its highest with this file, 22.0 GiB of it for the functions turned on" in both.reason
    short = fit(100 * GIB, drafting="on")
    assert not short.ok and "Turning off a function frees up to 6.0 GiB." in short.reason
    # Short without them too: turning one off is not the way out.
    assert "Turning off" not in fit(90 * GIB, drafting="on").reason


@pytest.mark.parametrize("users, room, said, want", [
    (1, 10, (), {"drafting": "on"}),
    (2, 10, (), {}),
    (1, 5, (), {}),
    (1, 10, (("drafting", "off"),), {"drafting": "off"}),
    (1, 10, (("saved_chats", "4"),), {"drafting": "on", "saved_chats": "4"}),
    (1, 10, (("power", "80"),), {"power": "80"}),
])
def test_drafting_is_turned_on_only_where_it_can_only_help(users, room, said, want):
    usable = MODEL.charge(65536, users) + room * GIB
    got = _with_automatic_functions(EngineOptions(functions=said), "ds4", MODEL.model_id, 65536, users, usable)
    assert dict(got.functions) == want


def test_a_kind_of_answer_that_got_slower_is_not_chosen_for_you(measured, monkeypatch):
    slower = dataclasses.replace(MODEL.functions[0], speeds=(("prose", 17, 14), ("JSON", 17, 20)))
    spec = dataclasses.replace(measured, proved=(dataclasses.replace(MODEL, functions=(slower,)),))
    assert functions.automatic(spec, MODEL.model_id, (), sessions=1, room=99 * GIB) == {}


def test_a_choice_survives_the_wire_the_record_and_a_relaunch():
    sent = {"drafting": "on", "saved_chats": "4"}
    options = _parse_engine_options({"runtime": "ds4", "engine_options": {"functions": sent}})
    assert options.functions == tuple(sent.items())
    assert relaunch.engine_options_wire(options) == {"functions": sent}
    assert _decode_engine_options({"functions": [["drafting", "on"], ["saved_chats", "4"]]}) == options
    for wrong in (["drafting"], {"drafting": True}, "on"):
        with pytest.raises(ValueError, match="must be an object of function names"):
            _parse_engine_options({"runtime": "ds4", "engine_options": {"functions": wrong}})


SCHEMA = {"type": "json_schema", "json_schema": {"name": "p", "schema": {"type": "object"}}}


@pytest.mark.parametrize("asked", [
    {"response_format": SCHEMA}, {"response_format": {"type": "json_object"}}, {"guided_json": {}},
    {"structured_outputs": {"regex": "a"}}])
def test_a_schema_the_engine_would_ignore_is_refused(asked):
    """ds4 answered with the wrong fields and a 200."""
    with RunningBackend(backend := FakeBackend()) as running:
        rows = {name: make_deployment(f"d-{name}", name, backend_url=running.base_url) for name in ("vllm", "ds4")}
        rows["ds4"].runtime = "ds4"
        with TestClient(create_app(build_deps(deployments=FakeDeployments(list(rows.values()))))) as client:
            def ask(model, **more):
                return client.post("/v1/chat/completions", json={
                    "model": model, "messages": [{"role": "user", "content": "hello"}], **more})

            refused = ask("ds4", **asked)
            assert refused.status_code == 400
            assert "served by ds4. JSON schema: ds4 ignores the schema" in refused.json()["error"]["message"]
            assert ask("vllm", **asked).status_code == 200
            assert ask("ds4").status_code == ask("ds4", response_format={"type": "text"}).status_code == 200
    assert backend


def test_the_runtimes_list_says_what_each_engine_can_do():
    with TestClient(create_app(build_deps())) as client:
        rows = {r["name"]: r for r in client.get("/api/runtimes").json()}
    assert set(rows) == set(ENGINES)
    for name, row in rows.items():
        assert {f["id"] for f in row["functions"]} >= set(functions.REQUIRED)
    drafting = next(f for f in rows["ds4"]["functions"] if f["id"] == "drafting")
    assert drafting["automatic"] and drafting["one_user"] and [c["value"] for c in drafting["choices"]] == ["off", "on"]
    assert rows["ds4"]["supports"]["own_flags"] is False and rows["vllm"]["supports"]["own_flags"] is True
