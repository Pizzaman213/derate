"""An engine in the table that cannot keep what derate says about it.

Each test is one row of "Adding an engine" in `Drate_infrince/README.md`, asked
of every entry in `ENGINES`, so a new engine is held to the list the day it is
added. What only a launch can show (streaming, a full window's memory, exiting
on a failed start) is in the `derate-add-engine` skill, not here; health paths, refused splits and
declared flags are the conformance harness's (`tests/Drate_infrince.py`).
"""

from __future__ import annotations

import shlex

import pytest

from backend.models.deploy.adopt import parse_serve_command
from backend.models.Drate_infrince import catalog
from backend.models.Drate_infrince.command import render
from backend.models.Drate_infrince.engines import ENGINES
from backend.models.resolver import imageprobe
from backend.models.resolver.support import RUNTIMES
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
