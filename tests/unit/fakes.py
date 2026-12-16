"""Scripted doubles for the coordinator's side of the node agent, and the
one ``LaunchContext`` builder every renderer test starts from.

``FakeAgentClient`` answers the agent verbs (images, pull jobs, weights jobs,
free ports, workloads, logs) from a dict of canned responses per node and
records every call; ``FakeRegistry`` is the roster it addresses nodes from.
Nothing here opens a socket. Shared by ``test_launcher.py`` (the launcher
against scripted agents), ``test_prefetch.py`` (the gateway's weights
client against its own node's agent), ``test_deploy_adopt.py`` and
``test_deploy_reap.py`` (autoadopt and reap over the agents' workload tables).

``launch_ctx`` is a single-node vLLM launch of the 70B fixture with every
field a renderer reads; ``**over`` replaces any of them, and ``engine=
"llamacpp"`` swaps in the GGUF shape and its container path. Every test
that asserts over ``render(ctx, 0).argv`` builds its context here so an
added ``LaunchContext`` field is one edit.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from backend.models.Drate_infrince.agentclient import AgentClient, AgentError, NodeRef
from backend.models.Drate_infrince.command import LaunchContext
from backend.models.Drate_infrince.engines import spec_for
from tests import fixtures as fx

GGUF_HOST_PATH = (
    "/home/u/.cache/huggingface/hub/models--Qwen--Qwen2.5-0.5B-Instruct-GGUF/"
    "snapshots/abc123/qwen2.5-0.5b-instruct-q4_k_m.gguf"
)
GGUF_CONTAINER_PATH = (
    "/cache/huggingface/hub/models--Qwen--Qwen2.5-0.5B-Instruct-GGUF/snapshots/"
    "abc123/qwen2.5-0.5b-instruct-q4_k_m.gguf"
)
GGUF_MODEL_ID = "Qwen/Qwen2.5-0.5B-Instruct-GGUF/qwen2.5-0.5b-instruct-q4_k_m.gguf"


#: Engines given the file's path in the container rather than a repository.
GGUF_BY_PATH = ("llamacpp", "ds4")


def launch_ctx(engine: str = "vllm", **over) -> LaunchContext:
    base = dict(
        shape=fx.LLAMA_3_3_70B,
        plan=fx.single_node_plan(),
        engine=spec_for(engine),
        context_length=8192,
        max_concurrent_seqs=4,
        served_name="llama",
        port=8100,
        gpu_memory_utilization=0.9,
        image="ghcr.io/example/engine:1.0",
        engine_version="0.11.0",
        hosts=("192.168.11.13",),
        deployment_id="dep-1",
        workload_id="dw-0123456789ab",
    )
    if engine in GGUF_BY_PATH:
        base["model_path_in_container"] = GGUF_CONTAINER_PATH
        base["shape"] = dataclasses.replace(fx.LLAMA_3_3_70B, model_id=GGUF_MODEL_ID)
    base.update(over)
    return LaunchContext(**base)


class FakeRegistry:
    def __init__(self, *profiles):
        self._nodes = {p.node_id: fx.node_state(p) for p in profiles}

    def list_nodes(self):
        return list(self._nodes.values())

    def get_node(self, node_id):
        return self._nodes.get(node_id)

    def healthy_nodes(self):
        return list(self._nodes.values())


class FakeStream:
    def __init__(self, ref, path, params, on_line):
        self.ref, self.path, self.params, self.on_line = ref, path, params, on_line
        self.alive = True

    def close(self):
        self.alive = False


class FakeAgentClient(AgentClient):
    """Canned answers per ``"METHOD node path"``; a list is consumed in order
    and its last entry repeats; an exception instance is raised.

    A subclass of the real client so the verbs it composes out of ``get``
    and ``post`` (``images_present``, ``pull_image``, ``tail``) run the real
    code over the scripted answers; only the HTTP layer is replaced."""

    def __init__(self, registry: FakeRegistry):
        self.registry = registry
        self.timeout_s = 10.0
        self._http = None
        self.calls: list[tuple[str, str, str, Any]] = []
        self.script: dict[str, Any] = {}
        self.streams: list[FakeStream] = []
        self.closed = False

    # -- addressing, the way the real client does it --------------------------
    def refs(self, node_ids):
        out = []
        for node_id in node_ids:
            state = self.registry.get_node(node_id)
            if state is None:
                raise AgentError(node_id, "has no agent URL in the registry")
            out.append(NodeRef(node_id, state.profile.address, f"http://{state.profile.address}:18081", "tok-" + node_id))
        return out

    def refs_for_hosts(self, hosts):
        by_host = {n.profile.address: n.profile.node_id for n in self.registry.list_nodes()}
        ids = [by_host.get(h) for h in hosts]
        return None if any(i is None for i in ids) else self.refs(ids)

    # -- verbs ------------------------------------------------------------------
    def of(self, method: str, path_re: str) -> list[tuple[str, str, str, Any]]:
        return [c for c in self.calls if c[0] == method and re.search(path_re, c[2])]

    def _answer(self, method, ref, path, params=None, body=None):
        self.calls.append((method, ref.node_id, path, body if body is not None else params))
        key = f"{method} {ref.node_id} {path}"
        if key in self.script:
            answer = self.script[key]
            if isinstance(answer, list):
                answer = answer.pop(0) if len(answer) > 1 else answer[0]
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return self._default(method, ref, path, params, body)

    def _default(self, method, ref, path, params, body):
        if method == "GET" and path == "/agent/images":
            return 200, {r: {"present": True, "image_id": "sha256:img", "digest": None}
                         for r in params["refs"].split(",")}
        if method == "POST" and path == "/agent/images/pull":
            return 202, {"job_id": "pj-1"}
        if method == "GET" and path.startswith("/agent/images/pull/"):
            return 200, {"state": "done", "layers_total": 3, "layers_done": 3, "error": None}
        if method == "POST" and path == "/agent/images/prune-cache":
            return 200, {"removed": [], "failed": {}}
        if method == "POST" and path == "/agent/weights":
            return 202, {"job_id": "dl-1"}
        if method == "GET" and path == "/agent/weights":
            return 200, {"jobs": []}
        if method == "GET" and path == "/agent/weights/path":
            return 200, {"path": GGUF_HOST_PATH}
        if method == "GET" and path.startswith("/agent/weights/"):
            return 200, {"status": "done", "completed": 10, "total": 10, "rate_bps": None,
                         "eta_s": None, "error": None, "repo_id": "x"}
        if method == "GET" and path == "/agent/ports/free":
            return 200, {"port": params["start"]}
        if method == "POST" and path == "/agent/workloads":
            return 202, {"workload_id": body["workload_id"], "rank": body["rank"],
                         "container": f"derate-{body['workload_id']}-r{body['rank']}",
                         "state": "running", "exit_code": None}
        if method == "GET" and path == "/agent/workloads":
            return 200, {"workloads": [], "available": True, "reason": None}
        if method == "GET" and re.fullmatch(r"/agent/workloads/dw-[0-9a-f]{12}/command", path):
            return 404, {"code": "unknown_workload"}
        if method == "GET" and re.fullmatch(r"/agent/workloads/dw-[0-9a-f]{12}", path):
            return 200, {"ranks": [{"rank": 0, "state": "running", "exit_code": None}]}
        if method == "GET" and path.endswith("/logs"):
            return 200, f"log of rank {params['rank']} on {ref.node_id}\n"
        if method == "DELETE":
            return 200, {"ranks": [{"rank": 0, "state": "removed", "exit_code": 0}]}
        raise AssertionError(f"unscripted call {method} {path}")

    def get(self, ref, path, *, params=None, timeout=None):
        return self._answer("GET", ref, path, params=params or {})

    def post(self, ref, path, body, *, timeout=None):
        return self._answer("POST", ref, path, body=body)

    def delete(self, ref, path, *, params=None, timeout=None):
        return self._answer("DELETE", ref, path, params=params or {})

    def stream(self, ref, path, params, on_line, *, timeout=None):
        stream = FakeStream(ref, path, params, on_line)
        self.streams.append(stream)
        return stream

    def close(self):
        self.closed = True
