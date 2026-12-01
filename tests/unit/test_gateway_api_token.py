"""derate/core/backend/serving/gateway/auth.py -- the optional bearer-token gate on /api.

Unlike csrf.py, this is off by default: DERATE_API_TOKEN unset means every
existing no-auth workflow (derate/core/frontend/check.mjs, tests/model_sweep, loadtest.py, this
project's own documented curl workflows) keeps working unchanged.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.serving.gateway import GatewayDeps, GatewaySettings, create_app
from backend.serving.gateway.auth import is_unauthorized

# ---------------------------------------------------------------------------
# pure logic
# ---------------------------------------------------------------------------


def test_unset_token_is_always_a_noop():
    assert not is_unauthorized(path="/api/providers", authorization=None, token=None)


def test_missing_header_is_refused_once_a_token_is_configured():
    assert is_unauthorized(path="/api/providers", authorization=None, token="secret")


def test_wrong_token_is_refused():
    assert is_unauthorized(
        path="/api/providers", authorization="Bearer nope", token="secret"
    )


def test_matching_bearer_token_is_allowed():
    assert not is_unauthorized(
        path="/api/providers", authorization="Bearer secret", token="secret"
    )


def test_wrong_scheme_is_refused():
    assert is_unauthorized(
        path="/api/providers", authorization="Basic secret", token="secret"
    )


def test_unguarded_path_is_never_blocked():
    assert not is_unauthorized(path="/healthz", authorization=None, token="secret")


def test_v1_is_not_guarded_by_this_check():
    assert not is_unauthorized(
        path="/v1/chat/completions", authorization=None, token="secret"
    )


def test_node_join_stays_reachable_without_the_management_token():
    """A joining node carries its own short-lived enrollment token in the
    body, not this header -- see auth.py's module docstring."""
    assert not is_unauthorized(
        path="/api/nodes/join", authorization=None, token="secret"
    )


# ---------------------------------------------------------------------------
# wired into the app
# ---------------------------------------------------------------------------


def _client(settings: GatewaySettings | None = None) -> TestClient:
    app = create_app(GatewayDeps(), settings=settings or GatewaySettings())
    return TestClient(app)


# The session gate (gateway/authz.py) runs first and the bearer token is a
# second, optional gate behind it, so these tests sign in themselves -- as
# raw_http, sending the token on the sign-in too, which is /api like any other
# route as far as the token is concerned.
ADMIN = {
    "username": "token-admin",
    "email": "token-admin@derate.test",
    "password": "token-harbor-lamp-123456",
}


def _session(client: TestClient, token: str | None) -> dict[str, str]:
    headers = {"host": "localhost"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    reply = client.post("/api/setup/admin", json=ADMIN, headers=headers)
    assert reply.status_code == 200, reply.text
    cookie = next(
        part.split(";", 1)[0]
        for part in reply.headers.get_list("set-cookie")
        if part.startswith("derate_session")
    )
    return {"Cookie": cookie}


@pytest.mark.raw_http
def test_unset_token_reaches_the_route():
    with _client() as client:
        reply = client.get("/api/providers", headers=_session(client, None))
    assert reply.status_code == 200


@pytest.mark.raw_http
def test_missing_token_is_refused_before_the_route_runs():
    settings = GatewaySettings(api_token="secret")
    with _client(settings) as client:
        session = _session(client, "secret")
        reply = client.get("/api/providers", headers=session)
    assert reply.status_code == 401
    assert reply.json()["error"]["code"] == "invalid_api_token"


@pytest.mark.raw_http
def test_matching_bearer_token_reaches_the_route():
    settings = GatewaySettings(api_token="secret")
    with _client(settings) as client:
        session = _session(client, "secret")
        reply = client.get(
            "/api/providers", headers={**session, "Authorization": "Bearer secret"}
        )
    assert reply.status_code == 200


@pytest.mark.raw_http
def test_the_edge_answers_api_with_404_even_when_a_token_is_set():
    """The token check was outer middleware, so it ran before the edge's 404
    and told a WAN caller /api exists -- unlogged and unthrottled."""
    settings = GatewaySettings(api_token="secret", edge_port=18096)
    app = create_app(GatewayDeps(), settings=settings)
    edge = TestClient(app, base_url="http://testserver:18096", client=("127.0.0.1", 50000))
    reply = edge.get("/api/providers", headers={"CF-Connecting-IP": "203.0.113.9"})
    assert (reply.status_code, reply.json()["error"]["code"]) == (404, "not_found")


@pytest.mark.raw_http
def test_a_missing_token_is_refused_inside_the_gate():
    """Its 401 carries what every other refusal does: a request id and the
    security headers."""
    with _client(GatewaySettings(api_token="secret")) as client:
        reply = client.get("/api/providers")
    assert reply.json()["error"]["code"] == "invalid_api_token"
    assert reply.headers["x-request-id"].startswith("r-")
    assert reply.headers["x-content-type-options"] == "nosniff"


@pytest.mark.raw_http
def test_a_flood_without_the_token_goes_quiet_and_leaves_a_security_row(caplog):
    """With DERATE_API_TOKEN set every anonymous /api request stops at the
    token check, which had no noise budget and noted nothing: turning the
    hardening on turned the flood control off, and token guessing left no
    security event."""
    import logging

    from backend.contracts.auth import AuditAction
    from backend.serving.gateway.authz import NOISE_PER_ADDRESS_PER_MIN

    app = create_app(GatewayDeps(), settings=GatewaySettings(api_token="secret"))
    client = TestClient(app, client=("192.0.2.80", 1))
    with caplog.at_level(logging.INFO):
        codes = {
            client.get("/api/keys", headers={"Authorization": f"Bearer guess-{i}"}).status_code
            for i in range(NOISE_PER_ADDRESS_PER_MIN + 10)
        }
    assert codes == {401}
    access = [r for r in caplog.records if r.name == "gateway.access" and "ip=192.0.2.80 " in r.getMessage()]
    assert len(access) == NOISE_PER_ADDRESS_PER_MIN
    ctx = app.state.ctx
    assert ctx.secevents.close()
    entries, _ = ctx.auth_stores.auth.audit_page(action=AuditAction.SESSION_REFUSED.value)
    rows = [e for e in entries if e.ip == "192.0.2.80"]
    assert any(e.after.get("code") == "invalid_api_token" for e in rows)
    assert sum(e.after["count"] for e in rows) == NOISE_PER_ADDRESS_PER_MIN + 10
