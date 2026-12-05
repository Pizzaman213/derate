"""Who the live harness calls as, and how: the admin session and the API key
for the coordinator (the UI verifiers' own variables), the per-node agent token
off the coordinator's roster, and the two raw transports (an unauthenticated
HTTP call, a local ``docker`` CLI call) the assertions need where nothing else
answers. ``live_cases.py`` is the assertions; this is the access.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib import error, request

from backend.cluster.registry import identity


class LiveError(RuntimeError):
    """One sentence saying why the live run cannot go on."""


# --------------------------------------------------------------------------
# Credentials and the agent
# --------------------------------------------------------------------------


class _AuthHandler(request.BaseHandler):
    """Installs the admin session on ``/api`` and the key on ``/v1`` for one
    origin, so ``tests.spec_sweep``'s own helpers carry them unchanged."""

    handler_order = 100

    def __init__(self, origin: str, cookie: str | None, api_key: str) -> None:
        self.origin, self.cookie, self.api_key = origin, cookie, api_key

    def http_request(self, req):
        if req.full_url.startswith(self.origin):
            path = req.full_url[len(self.origin):]
            if path.startswith("/api") and self.cookie and not req.has_header("Cookie"):
                req.add_unredirected_header("Cookie", self.cookie)
            if path.startswith("/v1") and self.api_key and not req.has_header("Authorization"):
                req.add_unredirected_header("Authorization", f"Bearer {self.api_key}")
        return req

    https_request = http_request


def sign_in(origin: str) -> str:
    """Reach *origin*, log the admin in, install the auth handler. Returns
    the API key. ``LiveError`` names the origin or the variable that is
    missing -- one sentence, never a traceback."""
    origin = origin.rstrip("/")
    try:
        with request.urlopen(f"{origin}/api/auth/state", timeout=10.0):
            pass
    except (error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise LiveError(f"no coordinator answers at {origin} ({reason}); start one or pass --origin") from None
    missing = [v for v in ("DERATE_CHECK_API_KEY", "DERATE_CHECK_ADMIN_USER", "DERATE_CHECK_ADMIN_PASSWORD")
               if not os.environ.get(v)]
    if missing:
        raise LiveError(f"export {', '.join(missing)} -- the same credentials the UI verifiers use")
    body = json.dumps({"username": os.environ["DERATE_CHECK_ADMIN_USER"],
                       "password": os.environ["DERATE_CHECK_ADMIN_PASSWORD"]}).encode()
    req = request.Request(f"{origin}/api/auth/login", data=body, method="POST",
                          headers={"content-type": "application/json"})
    try:
        with request.urlopen(req, timeout=15.0) as res:
            cookie = res.headers.get("set-cookie") or ""
    except error.HTTPError as exc:
        raise LiveError(f"login as {os.environ['DERATE_CHECK_ADMIN_USER']} on {origin} answered {exc.code}") from None
    match = re.search(r"((?:__Host-)?derate_session)=([^;]+)", cookie)
    if not match:
        raise LiveError(f"login on {origin} set no derate_session cookie")
    api_key = os.environ["DERATE_CHECK_API_KEY"]
    request.install_opener(request.build_opener(_AuthHandler(origin, f"{match[1]}={match[2]}", api_key)))
    return api_key


@dataclass
class Agent:
    """One node's agent: its URL and the token the roster holds for it."""

    node_id: str
    url: str
    token: str

    def call(self, path: str, *, method: str = "GET", body: dict | None = None,
             timeout: float = 30.0) -> tuple[int, object]:
        data = None if body is None else json.dumps(body).encode()
        req = request.Request(self.url.rstrip("/") + path, data=data, method=method,
                              headers={"X-Derate-Token": self.token,
                                       **({"content-type": "application/json"} if data else {})})
        try:
            with request.urlopen(req, timeout=timeout) as res:
                raw = res.read()
                status = res.status
        except error.HTTPError as exc:
            raw, status = exc.read(), exc.code
        except (error.URLError, OSError) as exc:
            raise LiveError(f"{self.node_id}'s agent at {self.url} did not answer {method} {path}: {exc}") from None
        text = raw.decode("utf-8", "replace")
        try:
            return status, json.loads(text) if text else {}
        except ValueError:
            return status, text


def agents_from(data_dir: Path | None) -> dict[str, Agent]:
    """Every member's agent off the coordinator's own roster
    (``registry.json`` beside ``cluster.json`` in its data dir)."""
    if data_dir is None or not (data_dir / "registry.json").is_file():
        return {}
    roster = json.loads((data_dir / "registry.json").read_text())
    cluster = json.loads((data_dir / "cluster.json").read_text()) if (data_dir / "cluster.json").is_file() else {}
    out: dict[str, Agent] = {}
    for node_id, entry in (roster.get("members") or {}).items():
        url = entry.get("agent_url") or ""
        token = entry.get("agent_token") or (
            identity.agent_token(cluster["token"], node_id) if cluster.get("token") else "")
        if url and token:
            out[node_id] = Agent(node_id, url, token)
    return out


# --------------------------------------------------------------------------
# The coordinator, through spec_sweep's helpers
# --------------------------------------------------------------------------


def docker(*args: str) -> tuple[int, str]:
    try:
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return done.returncode, (done.stdout + done.stderr).strip()


def raw(url: str, *, headers: dict | None = None, body: bytes | None = None,
         timeout: float = 60.0) -> tuple[int, dict, bytes]:
    """``(status, headers, body)``; a backend that does not answer at all --
    not listening yet, gone -- is status 0, because for every caller here that
    is a reading to act on (wait, or fail the cell), never a harness crash."""
    req = request.Request(url, data=body, headers=headers or {}, method="POST" if body else "GET")
    try:
        with request.urlopen(req, timeout=timeout) as res:
            return res.status, dict(res.headers), res.read()
    except error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()
    except (error.URLError, OSError, TimeoutError) as exc:
        return 0, {}, str(getattr(exc, "reason", exc)).encode()
