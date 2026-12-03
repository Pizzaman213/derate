"""A model goes from nothing to answering and back, through the operator's API.

Every case here is ``slow`` and talks to a real coordinator over HTTP, signed
in the way an operator is (tests/live.py): plan, launch, wait for READY, find
it in ``/v1/models``, chat with it streamed and not, find the request in the
usage log, stop it, and see it stopped. Nothing is assembled in-process and
nothing is faked -- the unit suite owns every one of those steps separately,
and this is the only place they are asked to work one after another.

The coordinator must be NAMED: ``DERATE_CHECK_ORIGIN`` plus the
``DERATE_CHECK_ADMIN_USER`` / ``_PASSWORD`` / ``DERATE_CHECK_API_KEY`` the UI
verifiers use. A coordinator answering on :8088 without being named fails
rather than receiving a launch; see the module docstring of tests/live.py.

``DERATE_E2E_MODELS`` (comma-separated HuggingFace ids) replaces the default
list with the models production will actually serve.

    DERATE_CHECK_ORIGIN=http://localhost:18090 DERATE_CHECK_ADMIN_USER=... \\
      python3 -m pytest -q -m slow tests/unit/test_e2e_launch.py
"""

from __future__ import annotations

import json
import os
import time

import pytest

from tests import live

#: Small, ordinary, no `auto_map` (sparkrun runs the container offline, so a
#: checkpoint with remote code clears every gate and dies at load), and a chat
#: template, which pythia-70m in test_gateway.py does not have.
DEFAULT_MODELS = ("Qwen/Qwen3-0.6B",)

MODELS = tuple(
    m.strip() for m in (os.environ.get("DERATE_E2E_MODELS") or "").split(",") if m.strip()
) or DEFAULT_MODELS

#: Weights alone several times one machine's memory, so the fit gate has
#: nothing to weigh: pinned to one node, this is `wont_fit` on any GPU there is.
OVERSIZED = "deepseek-ai/DeepSeek-V3"

READY_TIMEOUT_S = 1800.0


def _served(session: live.Live) -> set[str]:
    reply = session.get("/v1/models", timeout=30)
    assert reply.status_code == 200, reply.text[:1000]
    return {row["id"] for row in reply.json().get("data", [])}


def _chat(served_name: str, **extra) -> dict:
    return {
        "model": served_name,
        "messages": [{"role": "user", "content": "Say hello in five words."}],
        "max_tokens": 32,
        "temperature": 0,
        **extra,
    }


def _first_node(session: live.Live) -> str:
    reply = session.get("/api/nodes", timeout=30)
    assert reply.status_code == 200, reply.text[:1000]
    for row in reply.json():
        node_id = row.get("node_id") or (row.get("profile") or {}).get("node_id")
        if node_id:
            return node_id
    pytest.fail("the coordinator lists no node to pin a launch to: %s" % reply.text[:500])


def _logged(session: live.Live, request_id: str, timeout: float = 60.0) -> list[dict]:
    """The request's rows in the usage log; the archive writes in batches."""
    deadline = time.monotonic() + timeout
    rows: list[dict] = []
    while time.monotonic() < deadline:
        reply = session.get("/api/requests", params={"request_id": request_id}, timeout=30)
        assert reply.status_code == 200, reply.text[:1000]
        rows = reply.json().get("rows") or []
        if rows:
            return rows
        time.sleep(3)
    return rows


@pytest.mark.slow
@pytest.mark.parametrize("model_id", MODELS)
def test_a_model_launches_answers_and_stops(model_id):
    session = live.require(launches=True)

    plan = session.post("/api/plan", timeout=300, json={"model_id": model_id, "concurrency": 1})
    assert plan.status_code == 200, plan.text[:2000]
    verdict = plan.json()["fit"]["verdict"]
    if verdict == "wont_fit":
        pytest.skip("the fit gate refuses %s here: %s" % (model_id, plan.json()["fit"].get("reason")))

    launched = live.launch(session, model_id, "vllm")
    dep = launched["deployment_id"]
    stopped = None
    try:
        record = live.wait_ready(session, dep, timeout=READY_TIMEOUT_S)
        served = record["served_name"]
        assert served in _served(session), "READY, and /v1/models does not list %r" % served

        # The same launch again is a conflict naming this deployment, not a
        # second copy and not a 502.
        again = session.post("/api/deployments", timeout=300, json={
            "model_id": model_id, "runtime": "vllm", "concurrency": 1,
        })
        if again.status_code < 300:  # a second copy started: do not leave it running
            live.stop(session, again.json()["deployment_id"])
        assert again.status_code == 409, again.text[:2000]
        body = again.json()
        assert body["error"]["code"] == "already_deployed", body
        assert body["conflict"]["deployment_id"] == dep, body["conflict"]

        reply = session.post("/v1/chat/completions", timeout=300, json=_chat(served))
        assert reply.status_code == 200, reply.text[:2000]
        answer = reply.json()
        message = answer["choices"][0]["message"]
        assert (message.get("content") or message.get("reasoning_content") or "").strip(), answer
        assert answer["usage"]["completion_tokens"] > 0, answer.get("usage")
        request_id = reply.headers.get("x-request-id")
        assert request_id, "the gateway answered without an X-Request-Id"

        events: list[str] = []
        with session.stream("POST", "/v1/chat/completions", timeout=300, json=_chat(
            served, stream=True, stream_options={"include_usage": True},
        )) as streamed:
            assert streamed.status_code == 200, streamed.read()[:2000]
            for line in streamed.iter_lines():
                if line.startswith("data:"):
                    events.append(line[5:].strip())
        assert events and events[-1] == "[DONE]", events[-3:]
        chunks = [json.loads(e) for e in events[:-1]]
        assert any(c.get("choices") and (c["choices"][0].get("delta") or {}) for c in chunks)
        usage = [c["usage"] for c in chunks if c.get("usage")]
        assert usage and usage[-1]["completion_tokens"] > 0, "the stream carried no usage"

        rows = _logged(session, request_id)
        assert rows, "request %s never appeared in /api/requests" % request_id
        assert rows[0].get("status") in (200, "200", "ok"), rows[0]
    finally:
        stopped = live.stop(session, dep, wait=300)

    assert stopped is not None and stopped["state"] == "stopped", stopped
    assert served not in _served(session), "%r is still offered after it stopped" % served


@pytest.mark.slow
def test_an_oversized_model_is_refused_with_the_gates_own_sentence():
    session = live.require(launches=True)
    request = {"model_id": OVERSIZED, "runtime": "vllm", "concurrency": 1,
               "node_ids": [_first_node(session)]}

    # Asked as a dry run first: if this ever fits, the test fails here
    # instead of putting 600 GB of weights on somebody's machine.
    plan = session.post("/api/plan", timeout=300, json=request)
    assert plan.status_code == 200, plan.text[:2000]
    fit = plan.json()["fit"]
    assert fit["verdict"] == "wont_fit", fit

    before = {d["deployment_id"] for d in session.get("/api/deployments").json()}
    reply = session.post("/api/deployments", timeout=300, json=request)
    assert reply.status_code == 400, reply.text[:2000]
    error = reply.json()["error"]
    assert error["code"] == "wont_fit", error
    assert error["message"] and error["message"] == reply.json()["fit"]["reason"], (
        "the refusal must be the fit gate's sentence, verbatim"
    )
    after = {d["deployment_id"] for d in session.get("/api/deployments").json()}
    assert after == before, "a refused launch left a deployment behind: %s" % (after - before)


@pytest.mark.slow
def test_a_runtime_that_does_not_exist_is_a_4xx_and_launches_nothing():
    session = live.require(launches=True)
    before = {d["deployment_id"] for d in session.get("/api/deployments").json()}
    reply = session.post("/api/deployments", timeout=300, json={
        "model_id": DEFAULT_MODELS[0], "runtime": "no-such-runtime", "concurrency": 1,
    })
    try:
        assert 400 <= reply.status_code < 500, reply.text[:2000]
        assert reply.json()["error"]["message"], reply.text[:2000]
    finally:
        if reply.status_code < 300:  # it launched after all: do not leave it running
            live.stop(session, reply.json()["deployment_id"])
    after = {d["deployment_id"] for d in session.get("/api/deployments").json()}
    assert after == before, "a refused launch left a deployment behind: %s" % (after - before)
