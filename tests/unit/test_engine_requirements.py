"""An engine in the table that cannot keep what derate says about it.

Each test is one row of "Adding an engine" in `Drate_infrince/README.md`, asked
of every entry in `ENGINES`, so a new engine is held to the list the day it is
added. What only a launch can show (streaming, a full window's memory, exiting
on a failed start) is in the `derate-add-engine` skill, not here; health paths, refused splits and
declared flags are the conformance harness's (`tests/Drate_infrince.py`).
"""

from __future__ import annotations

import dataclasses
import re
import shlex
from pathlib import Path

import pytest

from backend.contracts.deployment import EngineOptions
from backend.models.deploy.adopt import parse_serve_command
from backend.models.Drate_infrince import catalog
from backend.models.Drate_infrince.command import render
from backend.models.Drate_infrince.engines import ENGINES, functions
from backend.models.resolver import imageprobe
from backend.models.resolver.support import RUNTIMES
from tests.Drate_infrince_data.function_cases import RUNS, proofs
from tests.unit.fakes import launch_ctx

#: Requirements an engine is known not to meet, and why it is here anyway. An
#: entry that has been met fails `test_a_known_gap_is_still_a_gap`.
KNOWN_GAPS: dict[tuple[str, str], str] = {}

every_engine = pytest.mark.parametrize("name", ENGINES)


def has_key(name: str) -> bool:
    return bool(ENGINES[name].api_key_env or ENGINES[name].api_key_arg)


@every_engine
def test_it_asks_for_the_deployments_key(name):
    assert has_key(name) or (name, "key") in KNOWN_GAPS, (
        f"{name} listens on the host network and its spec names no key variable"
    )


def test_a_known_gap_is_still_a_gap():
    closed = [name for name, what in KNOWN_GAPS if what == "key" and has_key(name)]
    assert not closed, f"{closed} now ask for a key: take them out of KNOWN_GAPS"


@every_engine
def test_it_can_be_told_the_context_and_the_concurrency(name):
    spec = ENGINES[name]
    assert spec.context_arg and spec.max_seqs_arg


@every_engine
def test_derate_can_read_its_log(name):
    markers = ENGINES[name].markers
    assert markers.loading and markers.starting and markers.fatal


@every_engine
def test_it_has_an_image_for_at_least_one_kind_of_machine(name):
    rows, problems = catalog.load(name)
    assert not problems
    assert any(row.shipped for row in rows)


@every_engine
def test_its_version_can_be_read_from_the_image(name):
    # The pin check's three ways, in its order; the last runs `<binary> --version`.
    spec = ENGINES[name]
    assert name in imageprobe.SCRIPTS or spec.version_probe or len(spec.binary) == 1


@every_engine
def test_it_says_which_models_it_loads(name):
    assert RUNTIMES[name].architectures or ENGINES[name].proved, f"{name} claims no model"


@every_engine
def test_an_engine_that_splits_can_say_so_on_its_command_line(name):
    assert not ENGINES[name].shards or (ENGINES[name].tp_arg and ENGINES[name].multinode)


@every_engine
def test_its_own_command_is_read_back_as_itself(name):
    """A coordinator that lost its records reads a running container's command.
    One it takes for another engine's is recorded with the wrong model and
    context."""
    ctx = launch_ctx(name)
    found = parse_serve_command(shlex.join(render(ctx, 0).argv))
    assert found is not None and found.runtime == name
    assert (found.context_length, found.max_concurrent_seqs) == (
        ctx.context_length, ctx.max_concurrent_seqs,
    )


# -- what it can do -----------------------------------------------------------


@every_engine
def test_it_answers_for_every_function(name):
    """ds4 went in with nobody having asked whether it could draft or keep to a
    schema: it did neither, and said so nowhere."""
    said = [f.id for f in ENGINES[name].functions]
    assert len(said) == len(set(said))
    missing = [label for fn, label in functions.REQUIRED.items() if fn not in said]
    assert not missing, f"{name} does not say whether it can do: {', '.join(missing)}"


#: The commit a proved engine's image is built from: its tag is local, and moves.
PINNED = {"ds4": re.search(r"^ARG DS4_REF=(\w+)$", (Path(__file__).parents[2] / "docker/ds4.Dockerfile").read_text(), re.M)[1]}


def unanswered(name: str) -> list[str]:
    """What is wrong with *name*'s list: every entry is proved or explained."""
    spec, kept = ENGINES[name], proofs(name)
    out = []
    if kept.get("image") != spec.default_image:
        out.append(f"the proofs are of {kept.get('image')}, and it runs {spec.default_image}")
    if spec.proved is not None and kept.get("commit") != PINNED.get(name):
        out.append(f"the proofs are of {name} {kept.get('commit')}, and its image is built from {PINNED.get(name)}")
    for f in spec.functions:
        if f.state == functions.WORKS and f.id not in kept.get("seen", {}):
            out.append(f"{f.id} works, and nobody has seen it: python3 -m tests.Drate_infrince --live --functions "
                       f"--record --engine {name} --origin <a test coordinator>")
        if f.state != functions.WORKS and not f.why:
            out.append(f"{f.id} is {f.state} with no reason")
        if f.state != functions.WORKS and f.choices:
            out.append(f"{f.id} is {f.state} and still has choices")
        if f.state not in (functions.WORKS, functions.REFUSED, functions.NOT_OFFERED):
            out.append(f"{f.id} is {f.state!r}")
    return out


@every_engine
def test_every_function_is_proved_or_explained(name):
    assert not unanswered(name), "\n".join(unanswered(name))


@every_engine
@pytest.mark.parametrize("change", [
    dict(state=functions.NOT_OFFERED, why=""), dict(id="never_seen"), dict(state="")])
def test_a_blank_is_caught(name, change, monkeypatch):
    spec = ENGINES[name]
    broken = dataclasses.replace(spec.functions[0], **change)
    monkeypatch.setitem(ENGINES, name, dataclasses.replace(spec, functions=(broken, *spec.functions[1:])))
    assert any(broken.id in line for line in unanswered(name))


@every_engine
def test_something_looks_for_every_function_that_works(name):
    looked_for = {check for run in RUNS[name] for check in run.checks}
    assert {f.id for f in ENGINES[name].functions if f.state == functions.WORKS} <= looked_for


def choices_dropped(spec) -> list[str]:
    """Choices a launch can ask for that are not on its command line."""
    out = []
    for f in spec.functions:
        for c in f.choices[1:]:
            picked = functions.with_needed(spec, [(f.id, c.value)])
            ctx = launch_ctx(spec.name, engine_options=EngineOptions(functions=tuple(picked.items())),
                             max_concurrent_seqs=1, function_paths=tuple((g.id, "/cache/f.gguf") for g in spec.functions))
            for model in spec.proved or ():
                if functions.refusal(spec, model.model_id, picked.items(), 1) is None:
                    ctx = dataclasses.replace(ctx, shape=dataclasses.replace(ctx.shape, model_id=model.model_id))
                    off = dataclasses.replace(ctx, engine_options=EngineOptions())
                    if render(ctx, 0).argv == render(off, 0).argv:
                        out.append(f"{f.id}={c.value}")
    return out


@every_engine
def test_a_choice_is_on_the_command_line_and_has_a_price(name):
    """A choice with no flag behind it is a switch that does nothing, and one
    on an engine with no measured models (`proved`) is charged nothing."""
    spec = ENGINES[name]
    assert not choices_dropped(spec)
    assert spec.proved is not None or not any(f.choices for f in spec.functions)


@every_engine
def test_the_flags_an_answer_names_are_the_ones_a_launch_gets(name):
    spec = ENGINES[name]
    said = {f.id: f.flags for f in spec.functions if f.flags}
    for fn, flag in (("concurrency", spec.max_seqs_arg), ("too_long", spec.context_arg)):
        assert fn not in said or said[fn] == (flag,)


@every_engine
def test_a_function_that_does_not_work_is_refused_not_dropped(name):
    spec = ENGINES[name]
    for f in spec.functions:
        for value in ("on", *(c.value for c in f.choices)):
            refused = functions.refusal(spec, None, [(f.id, value)], 1)
            if f.state != functions.WORKS or f.choice(value) is None:
                assert refused and f.name in refused
    assert "has no function 'nonsense'" in functions.refusal(spec, None, [("nonsense", "on")])


@pytest.mark.parametrize("name, model", [(n, m) for n, s in ENGINES.items() for m in s.proved or ()],
                         ids=lambda v: v if isinstance(v, str) else v.model_id.split("/")[-1][:24])
def test_every_choice_is_measured_or_explained_for_every_model(name, model):
    """The screen greys a choice out for a model that cannot have it, and says
    why: "nobody has measured it" is only for a row somebody is still filling in."""
    spec = ENGINES[name]
    blank = [f.id for f in spec.functions if f.choices and (
        (row := model.function(f.id)) is None
        or not row.why_not and {c.value for c in f.choices[1:]} != set(dict(row.extra)))]
    assert not blank, f"{model.model_id} says nothing about {', '.join(blank)}"
