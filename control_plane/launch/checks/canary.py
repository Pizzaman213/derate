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


def check(post: Post, *, model: str, timeout: float = DEFAULT_TIMEOUT_S) -> CheckResult:
    """Ask for one token through *post* and judge what came back."""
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


def http_post(origin: str, *, api_key: str | None = None) -> Post:
    """A ``Post`` that talks to *origin* with urllib (no dependency, no event
    loop: it runs on the manager's ready-waiter thread)."""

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
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(_MAX_BODY)
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read(_MAX_BODY) if hasattr(exc, "read") else b""
            status = exc.code
        except (urllib.error.URLError, OSError) as exc:
            return None, None, str(getattr(exc, "reason", exc))
        try:
            return status, json.loads(raw), None
        except ValueError:
            return status, raw.decode(errors="replace"), None

    return post
