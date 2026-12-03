"""A state file derate cannot read is kept, never overwritten; one from a newer
build is refused, never read as empty.

Every store under the data directory used to log a bad file and read it as
empty, and the next ordinary save then wrote over the only copy. cluster.json
was worse: an unparsable one minted a new cluster token in place, orphaning
every member. ``core/jsonstore.py`` is the one rule; these pin each store to it.
"""

from __future__ import annotations

import json
import stat

import pytest

from backend.core import fsutil, jsonstore
from backend.core.jsonstore import StoreTooNew
from backend.cluster.registry.enrollment import EnrollmentStore
from backend.cluster.registry.identity import (
    IdentityUnreadable,
    load_or_create_identity,
    read_identity,
)
from backend.cluster.registry.roster import load_roster, save_roster

GARBAGE = "{this is not json"


def _kept(path):
    return sorted(path.parent.glob(path.name + jsonstore.CORRUPT_SUFFIX + "*"))


# -- the helper ---------------------------------------------------------------


def test_missing_is_none_and_nothing_is_created(tmp_path):
    assert jsonstore.load_object(tmp_path / "x.json") is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "body",
    [GARBAGE.encode(), b"[1, 2]", b'"a string"', b"\xff\xfe not utf-8", b'{"version": "two"}'],
)
def test_an_unusable_file_is_moved_aside_with_its_bytes_intact(tmp_path, body, caplog):
    path = tmp_path / "x.json"
    path.write_bytes(body)
    assert jsonstore.load_object(path, newest=1) is None
    assert not path.exists()
    [kept] = _kept(path)
    assert kept.read_bytes() == body
    assert any(r.levelname == "ERROR" and str(kept) in r.getMessage() for r in caplog.records)


def test_the_message_never_quotes_the_file(tmp_path, caplog):
    """secrets.json and oauth.json hold nothing but secrets."""
    path = tmp_path / "secrets.json"
    path.write_text('{"OPENAI": "sk-live-value-that-must-not-be-logged",')
    jsonstore.load_object(path)
    assert "sk-live-value" not in caplog.text


def test_two_bad_files_in_one_second_both_survive(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("first{")
    jsonstore.load_object(path)
    path.write_text("second{")
    jsonstore.load_object(path)
    assert sorted(p.read_text() for p in _kept(path)) == ["first{", "second{"]


def test_a_newer_version_is_refused_and_left_alone(tmp_path):
    path = tmp_path / "x.json"
    path.write_text('{"version": 7}')
    with pytest.raises(StoreTooNew, match="version 7.*up to version 2"):
        jsonstore.load_object(path, newest=2)
    assert path.read_text() == '{"version": 7}' and not _kept(path)


def test_an_older_or_absent_version_reads(tmp_path):
    path = tmp_path / "x.json"
    path.write_text('{"version": 1, "a": 1}')
    assert jsonstore.load_object(path, newest=2) == {"version": 1, "a": 1}
    path.write_text('{"a": 1}')
    assert jsonstore.load_object(path, newest=2) == {"a": 1}


def test_an_empty_file_is_an_empty_object(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("  \n")
    assert jsonstore.load_object(path) == {}


def test_the_atomic_write_is_synced_and_private(tmp_path, monkeypatch):
    synced = []
    real = fsutil.os.fsync
    monkeypatch.setattr(fsutil.os, "fsync", lambda fd: (synced.append(fd), real(fd)))
    path = tmp_path / "sub" / "f.json"
    fsutil.write_private_atomic(path, "{}")
    assert path.read_text() == "{}" and synced
    if fsutil.MODES_ARE_ENFORCED:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


# -- cluster.json: refuse, never mint ----------------------------------------


def test_an_unparsable_cluster_file_is_kept_and_startup_refused(tmp_path):
    path = tmp_path / "cluster.json"
    path.write_text('{"cluster_id": "c-1", "token": "tok')  # truncated mid-write
    with pytest.raises(IdentityUnreadable, match="will not mint"):
        load_or_create_identity(tmp_path)
    [kept] = _kept(path)
    assert kept.read_text().startswith('{"cluster_id": "c-1"')
    assert not path.exists()


def test_a_restart_after_the_refusal_still_refuses(tmp_path):
    """A restart policy brings the process straight back; with the file moved
    aside, a plain "missing" read would mint over the preserved copy."""
    (tmp_path / "cluster.json").write_text(GARBAGE)
    with pytest.raises(IdentityUnreadable):
        load_or_create_identity(tmp_path)
    with pytest.raises(IdentityUnreadable, match="corrupt"):
        load_or_create_identity(tmp_path)
    with pytest.raises(IdentityUnreadable):
        read_identity(tmp_path)
    assert not (tmp_path / "cluster.json").exists()


def test_a_cluster_file_that_is_not_an_object_is_refused(tmp_path):
    (tmp_path / "cluster.json").write_text("[]")
    with pytest.raises(IdentityUnreadable):
        read_identity(tmp_path)


def test_the_identity_write_is_one_rename(tmp_path, monkeypatch):
    """The old write truncated cluster.json in place: a crash mid-write left an
    empty file, which the next start read as "no identity" and minted over."""
    calls = []
    real = fsutil.write_private_atomic
    monkeypatch.setattr(
        fsutil, "write_private_atomic", lambda p, t: (calls.append(p), real(p, t))
    )
    identity = load_or_create_identity(tmp_path)
    assert calls == [tmp_path / "cluster.json"]
    assert json.loads(calls[0].read_text())["token"] == identity.token


# -- each store ----------------------------------------------------------------


def test_node_id(tmp_path, monkeypatch):
    from backend.cluster.registry import nodeident

    monkeypatch.setattr(nodeident.socket, "gethostname", lambda: "spark-01")
    (tmp_path / "node.json").write_text(GARBAGE)
    assert nodeident.load_or_create_node_id(tmp_path) == "spark-01"
    assert _kept(tmp_path / "node.json")[0].read_text() == GARBAGE


def test_roster(tmp_path):
    path = tmp_path / "registry.json"
    path.write_text(GARBAGE)
    assert load_roster(tmp_path) == {"members": {}, "candidates": {}}
    save_roster(tmp_path, {"spark-02": {}}, {})
    assert _kept(path)[0].read_text() == GARBAGE


@pytest.mark.parametrize("body", [GARBAGE, "[]", '"tokens"'])
def test_enrollment_tokens(tmp_path, body):
    """Valid JSON that is not an object used to be an AttributeError at startup."""
    path = tmp_path / "enrollments.json"
    path.write_text(body)
    store = EnrollmentStore(tmp_path)
    assert store.live() == []
    store.mint()
    assert _kept(path)[0].read_text() == body


def test_providers(tmp_path):
    from backend.serving.providers.state.store import SCHEMA_VERSION, ProviderStore

    path = tmp_path / "providers.json"
    path.write_text(GARBAGE)
    store = ProviderStore(path)
    assert store.load() == []
    store.save([])
    assert _kept(path)[0].read_text() == GARBAGE
    path.write_text(json.dumps({"version": SCHEMA_VERSION + 1, "providers": []}))
    with pytest.raises(StoreTooNew):
        store.load()


def test_providers_still_reads_the_bare_list_format(tmp_path):
    from backend.serving.providers.state.store import ProviderStore

    path = tmp_path / "providers.json"
    path.write_text(json.dumps([{"provider_id": "p1", "kind": "custom"}]))
    [(provider, _)] = ProviderStore(path).load()
    assert provider.provider_id == "p1" and not _kept(path)


def test_secrets(tmp_path):
    from backend.serving.providers.state.secrets import SecretStore

    path = tmp_path / "secrets.json"
    path.write_text('{"A": "value-one",')
    store = SecretStore(path, env={})
    assert store.get("A") is None
    store.put("B", "value-two")
    assert _kept(path)[0].read_text() == '{"A": "value-one",'
    assert json.loads(path.read_text()) == {"B": "value-two"}


def test_oauth(tmp_path):
    from backend.core.redaction import Redactor
    from backend.serving.providers.state.oauth_store import _VERSION, OAuthStore

    path = tmp_path / "oauth.json"
    path.write_text(GARBAGE)
    store = OAuthStore(path, redactor=Redactor())
    assert store.get("x") is None
    store.host_id()
    assert _kept(path)[0].read_text() == GARBAGE
    path.write_text(json.dumps({"version": _VERSION + 1, "records": {}}))
    with pytest.raises(StoreTooNew):
        store.get("x")


def test_routing(tmp_path):
    from backend.serving.gateway.routing_store import SCHEMA_VERSION, RoutingStore

    path = tmp_path / "routing.json"
    # Parses, but a policy this build has never heard of.
    path.write_text(json.dumps({"version": 1, "overrides": {"m": "telepathy"}}))
    store = RoutingStore(path)
    assert store.load().overrides == {}
    assert "telepathy" in _kept(path)[0].read_text()
    path.write_text(json.dumps({"version": SCHEMA_VERSION + 1}))
    with pytest.raises(StoreTooNew):
        store.load()


def test_apps(tmp_path):
    from backend.serving.apps.store import SCHEMA_VERSION, AppStore

    path = tmp_path / "apps.json"
    path.write_text(GARBAGE)
    store = AppStore(path, custom_root=tmp_path / "custom")
    assert store.all() == {}
    assert _kept(path)[0].read_text() == GARBAGE
    path.write_text(json.dumps({"version": SCHEMA_VERSION + 1, "installed": []}))
    with pytest.raises(StoreTooNew):
        store.all()
