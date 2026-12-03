"""Smoke-tests every route the gateway contract declares against a live
coordinator.

``derate/core/backend/contracts/routes.json`` (built by
``derate/core/backend/contracts/routes.py`` by walking the real Starlette app) is
the one enumeration of "every endpoint the gateway answers" that cannot
drift from the code -- see that module's docstring. Everything else that
touches routes exercises them in-process against ``TestClient``; nothing
sends a real HTTP request across the gateway's whole declared surface to a
process that is actually listening. This is that check.

It is a liveness check, not a correctness check: a 404 for a made-up
resource id is the *correct* answer for a resource-scoped route and passes.
Only a 5xx -- an unhandled exception, the class of bug this file exists to
catch -- fails. The body is never fully read for the same reason
``/api/metrics/stream`` exists: a route can legitimately keep the response
open, and this only needs the status line.

Every request is signed in (tests/live.py): a session on /api, a key on /v1.
Until it was, every gated route answered the anonymous caller its 401 and
``< 500`` passed for all of them without one handler running -- so a signed-in
request that still comes back 401 fails here too. Skips only when nothing
answers ``/healthz``; a coordinator that answers while the admin and key
credentials are unset fails, naming them.

A few routes do something real with an empty body under an admin session --
start an update, sign every session out, clear the pins, mint a join token,
rotate the cluster token.
Those are sent anonymously and must answer 401 instead: the smoke run may be
pointed at a coordinator somebody is using, and a liveness check that
updates it is not one.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tests import live

_ROUTES_PATH = (
    Path(__file__).resolve().parents[2]
    / "derate"
    / "core"
    / "backend"
    / "contracts"
    / "routes.json"
)

#: Path-param placeholders by name. Anything not listed gets a plain
#: nonexistent-id string -- the route only needs a syntactically acceptable
#: segment, and "does the resource-scoped handler 500 on a miss" is exactly
#: what a made-up id exercises. `pid` is typed as int by the handler, so a
#: non-numeric placeholder would only prove FastAPI's own coercion works.
_PLACEHOLDERS = {"pid": "999999"}


def _fill(path: str) -> str:
    out: list[str] = []
    param = ""
    depth = 0
    for ch in path:
        if ch == "{":
            depth += 1
            param = ""
            continue
        if ch == "}":
            depth -= 1
            out.append(_PLACEHOLDERS.get(param, "does-not-exist"))
            continue
        if depth:
            param += ch
        else:
            out.append(ch)
    return "".join(out)


def _gateway_routes() -> list[tuple[str, str]]:
    routes = json.loads(_ROUTES_PATH.read_text(encoding="utf-8"))["gateway"]
    return [(method, row["path"]) for row in routes for method in row["methods"]]


#: Routes whose empty-body request under an admin session is an action, not
#: a validation error, and why. Sent anonymously; they must answer 401.
_ACTS_ON_EMPTY_BODY = {
    ("POST", "/api/update"): "starts an update of the coordinator",
    ("DELETE", "/api/auth/sessions"): "signs every session of the admin out",
    ("PUT", "/api/pins"): "replaces the operator's pins with none",
    ("POST", "/api/compute/measure"): "runs a matmul on the GPU in the serving image",
    ("POST", "/api/enroll"): "mints a join token",
    ("POST", "/api/sign-in/chatgpt"): "opens an OAuth listener",
    ("POST", "/api/setup/complete"): "records the setup wizard as finished",
    ("DELETE", "/api/storage/cache/resolver"): "empties the resolver cache",
    # Asks for current_password like the five below, and with it rotates.
    ("POST", "/api/cluster/token/rotate"): "rotates the cluster token",
}

#: Admin-level changes that ask for ``current_password`` first
#: (``auth_api.reauthenticated``). Sent without it, each one is a failed login
#: under the admin's name, and a handful lock that admin out -- the smoke
#: run's own, and the operator's if they are the same account. So these carry
#: it, and the empty rest of the body is still what they are refused for.
_ASKS_FOR_PASSWORD = {
    ("POST", "/api/admins"),
    ("DELETE", "/api/admins/{username}"),
    ("POST", "/api/keys"),
    ("POST", "/api/keys/{key_id}/enable"),
    ("POST", "/api/keys/{key_id}/rotate"),
}

#: Ends the session it is sent with, so it gets one of its own.
_ENDS_ITS_SESSION = {("POST", "/api/auth/logout")}


@pytest.mark.slow
def test_the_smoke_run_is_signed_in():
    """The precondition every row below leans on, stated once and loudly."""
    session = live.require()
    me = session.get("/api/auth/me", timeout=15)
    assert me.status_code == 200, me.text[:500]
    models = session.get("/v1/models", timeout=15)
    assert models.status_code == 200, (
        "DERATE_CHECK_API_KEY was refused on /v1: %s" % models.text[:500]
    )


@pytest.mark.slow
@pytest.mark.parametrize("method,path", _gateway_routes())
def test_route_resolves_without_a_server_error(method, path):
    session = live.require()
    url = _fill(path)
    kwargs = {"timeout": 15}
    # A deliberately incomplete body: proving validation runs before a
    # handler crashes on a missing field is the point, not exercising the
    # route's real business logic -- the unit suite already owns that,
    # per-route.
    if method in ("POST", "PUT", "PATCH"):
        kwargs["json"] = {}
    acts = _ACTS_ON_EMPTY_BODY.get((method, path))
    if acts:
        with httpx.stream(method, session.origin + url, **kwargs) as reply:
            assert reply.status_code == 401, (
                "%s %s -> %s to an anonymous caller; it %s, so it must be gated"
                % (method, path, reply.status_code, acts)
            )
        return
    if (method, path) in _ASKS_FOR_PASSWORD:
        kwargs["json"] = {"current_password": live.admin_password()}
    if (method, path) in _ENDS_ITS_SESSION:
        kwargs["headers"] = {"cookie": "%s=%s" % session.fresh_session()}
    with session.stream(method, url, **kwargs) as reply:
        assert reply.status_code < 500, (
            "%s %s -> %s (a route this contract declares must not 500)"
            % (method, path, reply.status_code)
        )
        signed = path.startswith(("/api", "/v1")) and path not in _OPEN
        assert not (signed and reply.status_code == 401), (
            "%s %s -> 401 to a signed-in request, so this row checked the gate "
            "and not the handler" % (method, path)
        )


#: Answered by name to anyone; a 401 from one of these is its own answer
#: (a wrong password, a reauthentication), not a lost session.
_OPEN = {"/api/auth/login", "/api/setup/admin", "/api/nodes/join", "/api/auth/state"}
