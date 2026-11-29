"""One tiny completion before a text deployment is called READY.

READY used to mean "the port answers and names our model". An engine can do
both and still be unable to produce a token (a bad kernel, a broken tokenizer,
a graph that was never captured), and the restart budget clears on READY, so a
deployment like that earned a fresh budget for nothing. One request with
``max_tokens=1`` is the cheapest evidence that decoding works at all.

What counts as a failure is deliberately narrow, because this check runs on
every text launch and has never seen the engine it is asked about:

* no answer at all (refused, reset, timed out): **failed**
* HTTP 5xx: **failed** -- the engine took the request and broke on it
* HTTP 2xx with a completion: **ok**
* HTTP 4xx: **inconclusive** -- the model does not take chat completions (a
  base model with no chat template answers 400), or the request was refused
  for a reason unrelated to decoding
* anything else (2xx with an odd body): **inconclusive**

The caller only runs it for ``Modality.TEXT``; an embedding or audio model is
never asked to chat.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from .result import CheckResult, failed, inconclusive, ok

CHAT_PATH = "/v1/chat/completions"

#: Generous on purpose. The first request after a launch can still be paying
#: for lazy initialisation on a large model, and a canary that kills a launch
#: for being slow once is worse than none.
DEFAULT_TIMEOUT_S = 120.0

_MAX_BODY = 256 * 1024
_SNIPPET = 300

#: A first request after load can still hit a cold path and 5xx once. The restart
#: budget clears only on READY, so failing a healthy-but-cold engine for that
#: spends attempts it did not earn. One more try, a few seconds later.
ATTEMPTS = 2
RETRY_PAUSE_S = 5.0

#: (HTTP status or None, parsed JSON body or None, transport error or None)
Reply = tuple[int | None, Any, str | None]
Post = Callable[[str, dict, float], Reply]


def request_body(model: str) -> dict:
    return {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with one word."}],
        "max_tokens": 1,
        "temperature": 0,
    }


def _snippet(payload: Any) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    return text[:_SNIPPET]


def check(
    post: Post,
    *,
    model: str,
    timeout: float = DEFAULT_TIMEOUT_S,
    attempts: int = ATTEMPTS,
    pause_s: float = RETRY_PAUSE_S,
    sleep: Callable[[float], None] = time.sleep,
) -> CheckResult:
    """Ask for one token through *post* and judge what came back.

    Only a ``failed`` answer is retried (``attempts`` in all); ``ok`` and
    ``inconclusive`` are final the first time.
    """
    result = _once(post, model, timeout)
    for _ in range(max(0, attempts - 1)):
        if not result.failed:
            break
        sleep(pause_s)
        result = _once(post, model, timeout)
    return result


def _once(post: Post, model: str, timeout: float) -> CheckResult:
    status, payload, error = post(CHAT_PATH, request_body(model), timeout)
    if status is None:
        return failed(
            "the backend passed its health check but did not answer a one-token "
            "completion: %s" % (error or "no response")
        )
    if 500 <= status < 600:
        return failed(
            "the backend answered a one-token completion with HTTP %d: %s"
            % (status, _snippet(payload))
        )
    if 400 <= status < 500:
        return inconclusive(
            "the one-token completion was refused with HTTP %d (this model may "
            "not take chat completions); not treated as a failure" % status
        )
    if 200 <= status < 300:
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if isinstance(choices, list) and choices:
            return ok("produced a completion")
        return inconclusive("HTTP %d but no completion in the body" % status)
    return inconclusive("unexpected HTTP %d" % status)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect. urllib re-issues the request to whatever
    ``Location`` names and forwards every header but Content-*, so a backend
    (or anything squatting on its port) could send the runtime key to another
    host. A 3xx is returned as an ``HTTPError`` instead and judged
    ``inconclusive`` -- a healthy engine does not redirect a completion."""

    def redirect_request(self, *args, **kwargs):  # noqa: D401
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _read_bounded(stream: Any, deadline: float) -> bytes:
    """Read up to ``_MAX_BODY`` bytes, giving up at *deadline*.

    urlopen's timeout bounds each socket read, not the request: a server that
    sends one byte every half second never trips it. A deadline checked between
    small reads does.
    """
    # read1 returns as soon as ANY data has arrived; read(n) waits for all n
    # bytes, which is exactly the slow drip this exists to bound.
    reader = getattr(stream, "read1", None) or stream.read
    chunks: list[bytes] = []
    size = 0
    while size < _MAX_BODY:
        if time.monotonic() > deadline:
            raise TimeoutError("the body did not finish within the time allowed")
        chunk = reader(min(8192, _MAX_BODY - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


def http_post(origin: str, *, api_key: str | None = None) -> Post:
    """A ``Post`` that talks to *origin* with urllib (no dependency, no event
    loop: it runs on the manager's ready-waiter thread).

    The reply body is returned with *api_key* removed from it, BEFORE anything
    truncates it: an error page that echoes the Authorization header would
    otherwise leave a half-cut key that no exact-match scrub can find.
    """

    def post(path: str, body: dict, timeout: float) -> Reply:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = "Bearer %s" % api_key
        request = urllib.request.Request(
            origin.rstrip("/") + path,
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        deadline = time.monotonic() + timeout
        try:
            with _OPENER.open(request, timeout=timeout) as response:
                raw = _read_bounded(response, deadline)
                status = response.status
        except urllib.error.HTTPError as exc:
            try:
                raw = _read_bounded(exc, deadline)
            except (TimeoutError, OSError):
                raw = b""
            status = exc.code
        except (urllib.error.URLError, OSError) as exc:
            return None, None, str(getattr(exc, "reason", exc))
        text = raw.decode(errors="replace")
        if api_key:
            text = text.replace(api_key, "[redacted]")
        try:
            return status, json.loads(text), None
        except ValueError:
            return status, text, None

    return post
