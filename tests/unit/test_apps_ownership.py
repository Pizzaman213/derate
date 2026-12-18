"""Whose app is it? A container is this derate's only if its own install made it.

Containers are named by app, so every coordinator on one machine sees every app
container there. On 2026-12-18 a throwaway coordinator showed the live Hermes,
Open WebUI and OpenClaw as its own, with Stop and Remove enabled.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from backend.serving.apps import AppError
from tests.unit.test_apps_manager import world  # noqa: F401 -- the fixture


@pytest.fixture
def foreign(world):
    """`agent` runs here and this coordinator has no record of installing it."""
    world.docker.state["agent"] = "running"
    world.docker.calls.clear()
    return world


@pytest.mark.parametrize("act", [
    lambda m: m.start("agent"),
    lambda m: m.stop("agent"),
    lambda m: m.restart("agent"),
    lambda m: m.logs("agent"),
    lambda m: m.uninstall("agent", purge=False, actor="op"),
    lambda m: m.uninstall("agent", purge=True, actor="op"),
    lambda m: m.install("agent", "local-model", actor="op"),
    lambda m: m.set_model("agent", "local-model", actor="op"),
    lambda m: m.reset_password("agent", actor="op"),
    lambda m: m.renew_key("agent", actor="op"),
], ids=["start", "stop", "restart", "logs", "remove", "purge", "install", "model", "password", "key"])
def test_nothing_is_done_to_an_app_another_derate_installed(foreign, act):
    with pytest.raises(AppError) as refused:
        act(foreign.m)
    assert refused.value.code == "not_ours" and refused.value.status == 409
    assert "derate-app-agent" in refused.value.detail, "the container is named, so a lost one can be removed by hand"
    assert {c[0] for c in foreign.docker.calls} <= {"ps"}
    assert foreign.docker.state == {"agent": "running"}


def test_a_volume_with_no_record_here_is_never_deleted(world):
    """The other derate's app may be between two containers."""
    with pytest.raises(AppError) as refused:
        world.m.uninstall("agent", purge=True, actor="op")
    assert refused.value.code == "not_installed"
    assert world.docker.of("volume") == [] and world.docker.of("rm") == []


def test_the_card_says_another_derate_installed_it(foreign):
    card = foreign.m.one("agent")
    assert card["foreign"] is True and card["installed"] is None
    assert not card["installable"]
    assert card["refusal"].startswith("Installed by another derate on this machine.")


def test_the_cluster_tab_leaves_it_out(foreign):
    assert foreign.m.on_node() == []


def test_an_app_this_derate_installed_is_its_own(world):
    world.m.install("agent", "local-model", actor="op")
    assert world.m.one("agent")["foreign"] is False
    assert [a["id"] for a in world.m.on_node()] == ["agent"]


def test_a_container_in_no_catalog_is_another_derates_not_a_broken_definition(world):
    world.docker.state["stranger"] = "running"
    card = next(a for a in world.m.listing()["apps"] if a["id"] == "stranger")
    assert card["foreign"] is True
    assert "definition no longer loads" not in card["refusal"]


def _theirs(world):
    """Another derate's `agent` starts running here."""
    world.docker.state["agent"] = "running"
    world.docker.stamps["agent"] = "another install"


@pytest.mark.parametrize("stamped", [True, False], ids=["stamped", "from-before-stamps"])
def test_an_install_never_replaces_an_app_that_arrived_while_it_pulled(world, stamped):
    def arrives():
        _theirs(world)
        if not stamped:
            world.docker.stamps.clear()

    world.docker.during["pull"] = arrives
    world.m.install("agent", "local-model", actor="op")
    assert world.docker.state == {"agent": "running"} and world.docker.of("rm") == []
    card = world.m.one("agent")
    assert card["foreign"] is True and "already in use" in card["job"]["error"]
    assert world.store.get("agent") is None


def test_a_record_does_not_claim_a_container_another_derate_made_since(world):
    world.m.install("agent", "local-model", actor="op")
    world.docker.state.clear()
    _theirs(world)
    world.docker.calls.clear()
    for act in (lambda: world.m.stop("agent"), lambda: world.m.renew_key("agent", actor="op")):
        with pytest.raises(AppError) as refused:
            act()
        assert refused.value.code == "not_ours"
    assert {c[0] for c in world.docker.calls} <= {"ps"}
    assert world.m.one("agent")["foreign"] is True and world.m.on_node() == []


@pytest.mark.parametrize("stamp", ["another install", ""], ids=["stamped", "by-an-older-derate"])
def test_remove_clears_a_stale_record_and_leaves_the_other_app_alone(world, stamp):
    world.m.install("agent", "local-model", actor="op")
    key = world.store.get("agent").key_id
    world.docker.stamps["agent"] = stamp
    world.docker.calls.clear()
    assert world.m.one("agent")["foreign"] is True and "Clear the old record" in world.m.one("agent")["refusal"]
    assert world.m.uninstall("agent", purge=True, actor="op") == {"removed": True, "purged": False}
    assert {c[0] for c in world.docker.calls} <= {"ps"} and world.docker.state == {"agent": "running"}
    assert world.store.get("agent") is None
    assert key not in {k.key_id for k in world.keys.list_keys()}


def test_an_older_derate_can_still_read_the_records(world):
    world.m.install("agent", "local-model", actor="op")
    body = json.loads(world.store.path.read_text())
    assert body["stamped"] == ["agent"] and "stamped" not in body["installed"][0]
    assert world.store.get("agent").stamped is True


def test_a_failed_install_deletes_its_key_even_when_the_record_cannot_be_written(world):
    before = {k.key_id for k in world.keys.list_keys()}

    def broken(_record):
        raise OSError("disk full")

    world.store.put = broken
    world.m.install("agent", "local-model", actor="op")
    assert {k.key_id for k in world.keys.list_keys()} == before


def test_a_container_from_before_stamps_stays_manageable(world):
    world.m.install("agent", "local-model", actor="op")
    world.docker.stamps.clear()
    world.store.put(dataclasses.replace(world.store.get("agent"), stamped=False))
    assert world.m.one("agent")["foreign"] is False
    world.m.renew_key("agent", actor="op")
    assert world.m.one("agent")["job"]["error"] is None and world.docker.stamps["agent"]


def test_a_failed_install_that_docker_will_not_remove_is_still_ours(world):
    world.docker.fail = {"start", "rm"}
    world.m.install("agent", "local-model", actor="op")
    world.docker.fail = set()
    assert world.m.one("agent")["foreign"] is False
    world.m.uninstall("agent", purge=False, actor="op")
    assert world.docker.state == {} and world.store.get("agent") is None


@pytest.mark.parametrize("text", ["{", '{"version": 99}', '{"version": 1, "installed": [{"app_id": "agent", "new": 1}]}', b"\xff\xfe"])
def test_records_that_cannot_be_read_are_said_and_never_written_over(world, text):
    world.m.install("agent", "local-model", actor="op")
    text = text if isinstance(text, bytes) else text.encode()
    world.store.path.write_bytes(text)
    for act in (world.m.listing, lambda: world.m.stop("agent"),
                lambda: world.m.install("agent", "local-model", actor="op")):
        with pytest.raises(AppError) as refused:
            act()
        assert refused.value.code == "records_unreadable" and str(world.store.path) in refused.value.detail
    assert world.store.path.read_bytes() == text
    assert world.m.on_node() == [], "the Cluster tab still draws"


def test_logs_do_not_say_not_installed_when_docker_is_down(world):
    world.docker.available = False
    with pytest.raises(AppError) as refused:
        world.m.logs("agent")
    assert refused.value.code == "docker_unavailable"
