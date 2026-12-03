"""Signed-in access to a live coordinator, for the slow tests and the sweeps.

The Python half of ``derate/core/frontend/src/check/auth.mjs``, with the same
environment and the same rule. The gateway answers ``/api`` only to an admin
session and ``/v1`` only to a ``derate-`` key (``serving/gateway/authz.py``),
so anything here that talks to a real coordinator logs in first:

    DERATE_CHECK_ORIGIN           which coordinator (DERATE_E2E_ORIGIN is the
                                  older spelling and still read)
    DERATE_CHECK_ADMIN_USER       the admin to log in as -> a session for /api
    DERATE_CHECK_ADMIN_PASSWORD   that admin's password
    DERATE_CHECK_API_KEY          a derate- key -> `Authorization: Bearer` on /v1

Until this existed every live test probed ``GET /v1/models`` with no key, got
the 401 the gateway is supposed to answer, read it as "no coordinator" and
skipped -- so the real launches and the every-route smoke checked nothing on
any coordinator that had an admin, which is every coordinator. Two rules
replace that probe:

* Reachability is asked of ``GET /healthz``, the one route that is open by
  name. Nothing answering there is a skip: there is no coordinator.
* A coordinator that answers while the credentials are missing or wrong is a
  FAILURE that names the variables. A skip is never a pass.

And one more for anything that launches a model: the origin must be named.
``localhost:8088`` is the production port on a production box, and a test
run should not put a model on it because nobody said otherwise. A launching
test that finds a coordinator there without being pointed at it fails and
says so rather than launching.

No pytest at module level: the sweeps (``python3 -m tests.spec_sweep``) import
this too. :func:`require` is the pytest entry point and imports it itself.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass

import httpx

#: Where the UI verifiers default to, and so where a non-launching check may.
DEFAULT_ORIGIN = "http://localhost:8088"

ORIGIN_VARS = ("DERATE_CHECK_ORIGIN", "DERATE_E2E_ORIGIN")
USER_VAR = "DERATE_CHECK_ADMIN_USER"
PASSWORD_VAR = "DERATE_CHECK_ADMIN_PASSWORD"
KEY_VAR = "DERATE_CHECK_API_KEY"

_COOKIE = re.compile(r"((?:__Host-)?derate_session)=([^;]+)")


class LiveError(RuntimeError):
    """A coordinator answered and this run cannot use it. Always a failure."""


class Unreachable(LiveError):
    """Nothing is listening where we were pointed. The one honest skip."""


def configured_origin() -> str | None:
    """The origin somebody named, or None. Never a default."""
    for name in ORIGIN_VARS:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value.rstrip("/")
    return None


def unreachable_reason(origin: str, timeout: float = 5.0) -> str | None:
    """None when ``/healthz`` answers 200, else what happened instead."""
    try:
        reply = httpx.get(origin + "/healthz", timeout=timeout)
    except httpx.HTTPError as exc:
        return f"{type(exc).__name__}: {exc}"
    if reply.status_code != 200:
        return f"/healthz answered {reply.status_code}"
    return None


def login(origin: str, username: str, password: str) -> tuple[str, str]:
    """``POST /api/auth/login`` -> the session cookie as ``(name, value)``.

    Raises with the gateway's own sentence when the login is refused, so a
    wrong password reads as one rather than as a run of 401s.
    """
    reply = httpx.post(origin + "/api/auth/login", timeout=30,
                       json={"username": username, "password": password})
    if reply.status_code != 200:
        raise LiveError(f"login as {username!r} on {origin} answered "
                        f"{reply.status_code}: {reply.text[:300]}")
    for header in reply.headers.get_list("set-cookie"):
        found = _COOKIE.search(header)
        if found:
            return found.group(1), found.group(2)
    raise LiveError(f"login on {origin} set no derate_session cookie")


@dataclass
class Live:
    """One signed-in coordinator: a session for /api, a key for /v1."""

    origin: str
    username: str
    session: tuple[str, str]
    api_key: str

    def headers(self, path: str) -> dict[str, str]:
        if path.startswith("/api"):
            return {"cookie": "%s=%s" % self.session}
        if path.startswith("/v1") and self.api_key:
            return {"authorization": f"Bearer {self.api_key}"}
        return {}

    def _kwargs(self, path: str, kwargs: dict) -> dict:
        kwargs["headers"] = {**self.headers(path), **(kwargs.get("headers") or {})}
        kwargs.setdefault("timeout", 60)
        return kwargs

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        return httpx.request(method, self.origin + path, **self._kwargs(path, kwargs))

    def stream(self, method: str, path: str, **kwargs):
        """``httpx.stream`` with this run's credentials; a context manager."""
        return httpx.stream(method, self.origin + path, **self._kwargs(path, kwargs))

    def get(self, path: str, **kwargs) -> httpx.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs) -> httpx.Response:
        return self.request("POST", path, **kwargs)

    def delete(self, path: str, **kwargs) -> httpx.Response:
        return self.request("DELETE", path, **kwargs)

    def fresh_session(self) -> tuple[str, str]:
        """A second session for the same admin, for a call that ends one."""
        return login(self.origin, self.username, admin_password())


def admin_password() -> str:
    """For a route that asks for ``current_password`` again."""
    return os.environ.get(PASSWORD_VAR) or ""


_CONNECTED: dict[tuple, Live | LiveError] = {}


def connect(origin: str | None = None, *, launches: bool = False,
            need_key: bool = True) -> Live:
    """Log in, or raise :class:`Unreachable` / :class:`LiveError` saying why.

    *launches* refuses the default origin (see the module docstring).
    *need_key* is False for a caller that only ever talks to /api -- the
    sweeps -- so it is not failed for a key it would never send. Cached per
    process, failures included: route smoke asks once per route, and three
    hundred logins (or three hundred identical refusals) helps nobody.
    """
    named = (origin or "").rstrip("/") or configured_origin()
    cache_key = (named, launches, need_key)
    if cache_key not in _CONNECTED:
        try:
            _CONNECTED[cache_key] = _connect(named, launches=launches, need_key=need_key)
        except LiveError as exc:
            _CONNECTED[cache_key] = exc
    found = _CONNECTED[cache_key]
    if isinstance(found, LiveError):
        raise found
    return found


def _connect(named: str | None, *, launches: bool, need_key: bool) -> Live:
    origin = named or DEFAULT_ORIGIN
    if named is None and launches:
        if unreachable_reason(DEFAULT_ORIGIN) is None:
            raise LiveError(
                f"a coordinator answers on {DEFAULT_ORIGIN}, but a test that "
                f"launches models never picks its coordinator by default -- that "
                f"is the production port on a production box. Set "
                f"DERATE_CHECK_ORIGIN to the coordinator to launch on, with "
                f"{USER_VAR}, {PASSWORD_VAR} and {KEY_VAR}.")
        raise Unreachable("no coordinator named: set DERATE_CHECK_ORIGIN")
    why = unreachable_reason(origin)
    if why is not None:
        raise Unreachable(f"no coordinator on {origin} ({why}); set DERATE_CHECK_ORIGIN")
    user = os.environ.get(USER_VAR) or ""
    password = admin_password()
    key = os.environ.get(KEY_VAR) or ""
    wanted = [(USER_VAR, user), (PASSWORD_VAR, password)] + ([(KEY_VAR, key)] if need_key else [])
    missing = [name for name, value in wanted if not value]
    if missing:
        raise LiveError(
            f"a coordinator answers on {origin}, and without credentials every "
            f"gated route answers 401, which would make this check nothing. "
            f"Set {', '.join(missing)} (an admin's login and a derate- key; "
            f"POST /api/setup/admin on a fresh coordinator returns both).")
    return Live(origin, user, login(origin, user, password), key)


def auth_headers(origin: str, path: str) -> dict[str, str]:
    """Headers for one urllib request from a sweep. /api only, so no key."""
    return connect(origin, need_key=False).headers(path)


# -- pytest ------------------------------------------------------------------


def require(*, launches: bool = False) -> Live:
    """:func:`connect` for a test: unreachable skips, anything else fails."""
    import pytest

    try:
        return connect(launches=launches)
    except LiveError as exc:  # outside the except, so the report is one sentence
        refused = exc
    if isinstance(refused, Unreachable):
        pytest.skip(str(refused))
    pytest.fail(str(refused), pytrace=False)


#: The two refusals that are facts about the machine rather than the code:
#: the fit gate saying no for memory somebody else is holding. Everything
#: else a launch answers -- `launch_failed` included -- is a failing test.
SKIPPABLE_REFUSALS = ("wont_fit", "live_memory_insufficient")


def launch(live: Live, model_id: str, runtime: str = "vllm", **extra) -> dict:
    """POST /api/deployments, or skip on a memory refusal, or fail."""
    import pytest

    reply = live.post("/api/deployments", timeout=300, json={
        "model_id": model_id, "runtime": runtime, "concurrency": 1, **extra,
    })
    if reply.status_code >= 400:
        try:
            error = reply.json().get("error") or {}
        except ValueError:
            error = {}
        if error.get("code") in SKIPPABLE_REFUSALS:
            pytest.skip("cannot launch %s here: %s" % (model_id, error.get("message")))
        pytest.fail("launching %s: HTTP %s %s" % (model_id, reply.status_code, reply.text[:2000]),
                    pytrace=False)
    return reply.json()


def log_tail(live: Live, deployment_id: str, lines: int = 60) -> str:
    try:
        body = live.get(f"/api/deployments/{deployment_id}/logs",
                        params={"tail": lines}, timeout=60).json()
    except (httpx.HTTPError, ValueError) as exc:
        return f"(could not read the log: {exc})"
    rows = [r if isinstance(r, str) else str(r) for r in body.get("lines") or []]
    return "\n".join(rows) or "(the log is empty; source=%s)" % body.get("source")


def deployment(live: Live, deployment_id: str) -> dict:
    reply = live.get(f"/api/deployments/{deployment_id}", timeout=30)
    reply.raise_for_status()
    return reply.json()


def wait_ready(live: Live, deployment_id: str, timeout: float) -> dict:
    """Poll until READY, or fail with the record's last_error and its log.

    A launch is minutes and the interesting failures all happen inside it, so
    the failure a person needs is the one the deployment recorded and the
    last thing the runtime printed -- not "timed out".
    """
    import pytest

    started = time.monotonic()
    last: dict = {}
    while time.monotonic() - started < timeout:
        last = deployment(live, deployment_id)
        if last["state"] == "ready":
            return last
        if last["state"] in ("failed", "stopped"):
            break
        time.sleep(5)
    pytest.fail(
        "%s (%s) is %r after %.0fs\nlast_error: %s\n--- log tail ---\n%s"
        % (deployment_id, last.get("model_id"), last.get("state"),
           time.monotonic() - started,
           last.get("last_error") or "(none recorded)", log_tail(live, deployment_id)),
        pytrace=False,
    )


def stop(live: Live, deployment_id: str, *, wait: float = 0.0) -> dict | None:
    """DELETE, and with *wait* poll until STOPPED. Never raises: it runs in a
    ``finally`` and must not mask the reason the test failed."""
    try:
        live.delete(f"/api/deployments/{deployment_id}", timeout=120)
        deadline = time.monotonic() + wait
        while True:
            row = deployment(live, deployment_id)
            if row["state"] in ("stopped", "failed") or time.monotonic() >= deadline:
                return row
            time.sleep(3)
    except Exception:  # noqa: BLE001 - teardown
        return None
