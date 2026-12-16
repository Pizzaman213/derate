"""The live matrix of ``tests/Drate_infrince.py --live``: L1-L14, per engine,
against a running coordinator. The ``--direct`` variant that drives the local
node agent for an engine the coordinator correctly refuses to place is
``direct_cases.py``, built on the assertions here.

Every launch here is a real deployment, and every one is torn down in a
``finally``. The coordinator is reached only over HTTP, with the same
credentials the UI verifiers use (``DERATE_CHECK_API_KEY``,
``DERATE_CHECK_ADMIN_USER``/``_PASSWORD``); the node agent with the token the
coordinator's own roster holds (``--data-dir``); docker only for what nothing
else answers (``docker inspect`` of a rank's container, L7).
"""

from __future__ import annotations

import json
import os
import re
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib import error, request

from backend.models.Drate_infrince import flags
from backend.models.Drate_infrince.images import image_for
from backend.models.Drate_infrince.engines import spec_for
from backend.models.bench import metrics_scrape
from tests import spec_sweep
from tests.Drate_infrince_data.access import Agent, docker, raw
from tests.Drate_infrince_data.cases import FAIL, PASS, REFUSED, SKIP, Cell

#: One small checkpoint per engine. The tts row is the one checkpoint
#: ``models/runtimes/README.md`` records as launched through that server.
MODELS: dict[str, str] = {
    "vllm": "Qwen/Qwen2.5-0.5B-Instruct",
    "sglang": "Qwen/Qwen2.5-0.5B-Instruct",
    "llamacpp": "hf://Qwen/Qwen2.5-0.5B-Instruct-GGUF/qwen2.5-0.5b-instruct-q4_k_m.gguf",
    "tts": "Audio8/Audio8-TTS-Preview-0.6b",
    # The smallest file ds4 is proved on: 138 GiB to fetch, 54 GiB to serve.
    "ds4": "hf://antirez/qwen3.8-flash-next-gguf/Qwen3.8-Flash-Next-Q2.gguf",
}
GGUF_REPO, GGUF_FILE = "Qwen/Qwen2.5-0.5B-Instruct-GGUF", "qwen2.5-0.5b-instruct-q4_k_m.gguf"
READY_TIMEOUT_S = 1800.0
LIVE_CASES: tuple[str, ...] = tuple(f"L{i}" for i in range(1, 15))
_PHASES_WANTED = ("preparing", "loading", "starting")
#: Engines whose image is in no registry, only a tag on the machine it was built on.
_BUILT_HERE = ("tts", "ds4")
_UNIT = {"k": 1024, "m": 1024**2, "g": 1024**3}


@dataclass
class Live:
    """One engine's live session against one coordinator."""

    origin: str
    engine: str
    api_key: str
    node_ids: list[str] = field(default_factory=list)
    agents: dict[str, Agent] = field(default_factory=dict)
    data_dir: Path | None = None
    log: list[str] = field(default_factory=list)
    #: What this session launches, when it is not `MODELS`' (L14).
    model_id: str = ""
    #: Write what L14 saw to the engine's `proofs.json`.
    record: bool = False

    @property
    def spec(self):
        return spec_for(self.engine)

    @property
    def arch(self) -> str:
        """This machine's architecture in image terms: the image the local
        agent would run is the one `--direct` and the tts presence check ask
        about."""
        from backend.cluster.registry.probe import local_arch

        return local_arch(os.uname().machine)

    def say(self, text: str) -> None:
        self.log.append(text)
        print(f"    {text}", flush=True)

    def body(self, **over) -> dict:
        body: dict = {"model_id": self.model_id or MODELS[self.engine], "runtime": self.engine, "context": 2048,
                      "concurrency": 1, "target": "throughput",
                      "served_name": f"drate-{self.engine}-{int(time.time()) % 100000}"}
        if self.node_ids:
            body["node_ids"] = list(self.node_ids)
        if self.engine == "tts":
            # These checkpoints ship their architecture as remote code in the
            # repository (runtimes/README.md); the server refuses to load one
            # without the opt-in, which is the deployment's own field.
            body["trust_remote_code"] = True
        body.update(over)
        return body

    def clear(self) -> None:
        """Stop every live deployment of this engine's model. A node runs one
        copy of a model, and derate relaunches a deployment whose backend was
        lost (L10 kills one on purpose), so the successor would otherwise
        refuse the next case's launch as "already deployed"."""
        for row in spec_sweep._call(self.origin, "/api/deployments"):
            if row.get("model_id") == (self.model_id or MODELS[self.engine]) and row.get("state") not in ("stopped", "failed"):
                self.say(f"stopping leftover {row['deployment_id']} ({row.get('state')})")
                self.stop(row["deployment_id"])

    def launch(self, **over) -> str:
        self.clear()
        # The last case's memory takes a few seconds to come back, and the gate
        # is right to refuse until it has. Anything else it says is the answer.
        for patience in range(12, -1, -1):
            try:
                row = spec_sweep._call(self.origin, "/api/deployments", body=self.body(**over), method="POST")
                break
            except spec_sweep.SweepError as exc:
                if not patience or "It would fit on an idle machine" not in str(exc):
                    raise
                time.sleep(5.0)
        dep_id = row.get("deployment_id") or (row.get("deployment") or {}).get("deployment_id")
        if not dep_id:
            raise spec_sweep.SweepError(f"POST /api/deployments answered without a deployment_id: {row}")
        self.say(f"launched {dep_id}")
        return dep_id

    def wait_ready(self, dep_id: str, phases: set[str] | None = None) -> dict:
        """READY, FAILED or the runtime's own fatal line (`spec_sweep.wait_ready`,
        reading this engine's markers); phases from ``/api/activity``
        collected on the way when asked for."""
        def on_poll() -> None:
            if phases is None:
                return
            for item in spec_sweep._call(self.origin, "/api/activity").get("launches") or []:
                if item.get("deployment_id") == dep_id and item.get("phase"):
                    phases.add(item["phase"])

        return spec_sweep.wait_ready(self.origin, dep_id, timeout=READY_TIMEOUT_S,
                                     engine=self.engine, on_poll=on_poll)

    def logs(self, dep_id: str, tail: int) -> list[str]:
        try:
            body = spec_sweep._call(self.origin, f"/api/deployments/{dep_id}/logs?tail={tail}", timeout=30.0)
        except spec_sweep.SweepError:
            return []
        return [str(line) for line in body.get("lines") or []]

    def stop(self, dep_id: str) -> dict:
        spec_sweep.stop(self.origin, dep_id)
        deadline = time.time() + 120
        while time.time() < deadline:
            row = spec_sweep._call(self.origin, f"/api/deployments/{dep_id}")
            if row.get("state") in ("stopped", "failed"):
                return row
            time.sleep(2.0)
        return spec_sweep._call(self.origin, f"/api/deployments/{dep_id}")

    def container_of(self, dep_id: str, rank: int = 0) -> tuple[str, str] | None:
        """``(container name, workload id)`` of one rank, off docker's labels."""
        rc, out = docker("ps", "-a", "--filter", f"label=io.derate.deployment={dep_id}",
                          "--filter", f"label=io.derate.rank={rank}",
                          "--format", '{{.Names}}\t{{.Label "io.derate.workload"}}')
        if rc or not out:
            return None
        name, _, workload = out.splitlines()[0].partition("\t")
        return name, workload

    def local_agent(self) -> Agent | None:
        if self.node_ids and self.node_ids[0] in self.agents:
            return self.agents[self.node_ids[0]]
        return next(iter(self.agents.values()), None)


# --------------------------------------------------------------------------
# L2-L8: reads against a ready deployment (or a direct backend)
# --------------------------------------------------------------------------


def _backend_origin(row: dict) -> str:
    url = str(row.get("backend_url") or "")
    return url[:-3] if url.endswith("/v1") else url.rstrip("/")


def l2_health(live: Live, backend: str) -> Cell:
    status, _, _ = raw(backend + live.spec.health_path, timeout=30)
    return Cell(PASS) if status == 200 else Cell(FAIL, f"{live.spec.health_path} answered {status}")


def l3_models(live: Live, backend: str, served: str, *, through_gateway: bool) -> Cell:
    if through_gateway:
        listed = {m.get("id") for m in spec_sweep._call(live.origin, "/v1/models").get("data") or []}
        if served not in listed:
            return Cell(FAIL, f"/v1/models through the gateway lists {sorted(listed)[:5]}, not {served}")
    status, _, body = raw(backend + "/v1/models", timeout=30)
    want = 200 if not live.spec.api_key_env else 401
    if status != want:
        return Cell(FAIL, f"backend /v1/models without a key answered {status}, documented {want}")
    if want == 200 and served.encode() not in body:
        return Cell(FAIL, f"backend /v1/models does not list {served}")
    return Cell(PASS)


def _chat_body(served: str, **over) -> dict:
    return {"model": served, "max_tokens": 32,
            "messages": [{"role": "user", "content": "Say hello in five words."}], **over}


def _post_json(url: str, body: dict, headers: dict) -> tuple[int, dict | None, bytes]:
    status, _, text = raw(url, headers={**headers, "content-type": "application/json"},
                           body=json.dumps(body).encode(), timeout=300)
    try:
        return status, json.loads(text), text
    except ValueError:
        return status, None, text


def l4_completion(live: Live, base: str, served: str, headers: dict) -> Cell:
    if live.engine == "tts":
        # The voice library is the deployment's own: list it (the gateway
        # needs `?model=` to pick the deployment, and forwards the runtime's
        # OpenAI list envelope `{"object": "list", "data": [{"id": ...}]}`
        # unaltered -- runtimes/tts.py) and speak with its first voice rather
        # than a name nothing guarantees exists.
        status2, _, voices = raw(f"{base}/v1/audio/voices?model={served}", headers=headers, timeout=30)
        try:
            listed = [v for v in json.loads(voices).get("data") or [] if isinstance(v, dict) and v.get("id")]
        except (ValueError, AttributeError):
            listed = []
        if status2 != 200 or not listed:
            return Cell(FAIL, f"/v1/audio/voices answered {status2} with {len(listed)} voices: {voices[:120]!r}")
        voice = listed[0]["id"]
        status, _, audio = raw(base + "/v1/audio/speech", headers={**headers, "content-type": "application/json"},
                               body=json.dumps({"model": served, "input": "Hello from derate.", "voice": voice}).encode(),
                               timeout=300)
        if status != 200 or len(audio) <= 1024:
            return Cell(FAIL, f"/v1/audio/speech answered {status} with {len(audio)} bytes: {audio[:160]!r}")
        return Cell(PASS, f"{len(listed)} voice(s), {len(audio)} bytes")
    status, parsed, text = _post_json(base + "/v1/chat/completions", _chat_body(served), headers)
    if status != 200 or not parsed:
        return Cell(FAIL, f"chat answered {status}: {text[:120]!r}")
    message = (parsed.get("choices") or [{}])[0].get("message") or {}
    # A model that thinks first can spend all 32 tokens before it answers.
    content = message.get("content") or message.get("reasoning_content") or ""
    prompt_tokens = (parsed.get("usage") or {}).get("prompt_tokens") or 0
    if not content.strip():
        return Cell(FAIL, "empty content")
    if prompt_tokens <= 0:
        return Cell(FAIL, f"usage.prompt_tokens={prompt_tokens}")
    return Cell(PASS)


def l5_stream(live: Live, base: str, served: str, headers: dict) -> Cell:
    if live.engine == "tts":
        return Cell(SKIP, "a speech endpoint streams no SSE")
    req = request.Request(base + "/v1/chat/completions", data=json.dumps(_chat_body(served, stream=True)).encode(),
                          headers={**headers, "content-type": "application/json"}, method="POST")
    chunks, last = 0, ""
    try:
        with request.urlopen(req, timeout=300) as res:
            for line in res:
                text = line.decode("utf-8", "replace").strip()
                if text.startswith("data:"):
                    chunks += 1
                    last = text[5:].strip()
    except error.HTTPError as exc:
        return Cell(FAIL, f"stream answered {exc.code}")
    if chunks < 2 or last != "[DONE]":
        return Cell(FAIL, f"{chunks} SSE chunk(s), last {last[:40]!r}")
    return Cell(PASS)


def l6_metrics(live: Live, backend: str, headers: dict) -> Cell:
    path = live.spec.metrics_path
    if path is None:
        return Cell(SKIP, f"{live.engine} declares no metrics_path")
    status, _, text = raw(backend + path, headers=headers, timeout=30)
    if status != 200:
        return Cell(FAIL, f"{path} answered {status}")
    series = metrics_scrape.parse(text.decode("utf-8", "replace"))
    return Cell(PASS, f"{len(series)} series") if series else Cell(FAIL, f"{path} parsed to no series")


def _shm_bytes(size: str) -> int:
    return int(size[:-1]) * _UNIT[size[-1]]


def l7_inspect(live: Live, name: str) -> Cell:
    rc, out = docker("inspect", name)
    if rc:
        return Cell(FAIL, f"docker inspect {name}: {out[:100]}")
    info = json.loads(out)[0]
    cfg, host = info.get("Config") or {}, info.get("HostConfig") or {}
    spec = live.spec
    problems = []
    if (cfg.get("Entrypoint") or [None])[0] != spec.binary[0]:
        problems.append(f"entrypoint {cfg.get('Entrypoint')} != {spec.binary[0]}")
    if host.get("ShmSize") != _shm_bytes(spec.container.shm_size):
        problems.append(f"ShmSize {host.get('ShmSize')} != {spec.container.shm_size}")
    if host.get("IpcMode") != "host":
        problems.append(f"IpcMode {host.get('IpcMode')!r}")
    ulimits = {u.get("Name") for u in host.get("Ulimits") or []}
    if not {"memlock", "stack"} <= ulimits:
        problems.append(f"Ulimits {sorted(ulimits)}")
    cmd = cfg.get("Cmd") or []
    if spec.api_key_arg is None and any(re.fullmatch(r"derate-[A-Za-z0-9_]+", t) for t in cmd):
        problems.append("a derate- key is on the command line")
    if "HF_HUB_OFFLINE=1" not in (cfg.get("Env") or []):
        problems.append("HF_HUB_OFFLINE=1 not in Config.Env")
    return Cell(FAIL, "; ".join(problems)) if problems else Cell(PASS)


def l8_log_markers(live: Live, lines: list[str]) -> Cell:
    starting = live.spec.markers.starting
    if any(m in line for line in lines for m in starting):
        return Cell(PASS)
    return Cell(FAIL, f"no starting marker in {len(lines)} lines")


def _read_cells(live: Live, backend: str, served: str, lines: list[str],
                name: str | None, through_gateway: bool) -> dict[str, Cell]:
    direct_headers = {"Authorization": f"Bearer {live.api_key}"}
    base = live.origin if through_gateway else backend
    cells = {
        "L2": l2_health(live, backend),
        "L3": l3_models(live, backend, served, through_gateway=through_gateway),
        "L4": l4_completion(live, base, served, direct_headers),
        "L5": l5_stream(live, base, served, direct_headers),
        "L6": l6_metrics(live, backend, direct_headers),
        "L7": l7_inspect(live, name) if name else Cell(FAIL, "no container carries this deployment's label"),
        "L8": l8_log_markers(live, lines),
    }
    return cells


# --------------------------------------------------------------------------
# L1 + L11 on one deployment, L9/L10/L12/L13 on their own
# --------------------------------------------------------------------------


def _failed_cells(ids: tuple[str, ...], reason: str) -> dict[str, Cell]:
    return {i: Cell(FAIL, reason) for i in ids}


def _unbuilt_image(live: Live) -> str | None:
    """What to build when this engine's image is made here and is not there."""
    if live.engine not in _BUILT_HERE or docker("image", "inspect", image_for(live.spec, live.arch))[0] == 0:
        return None
    return f"image missing: build docker/{live.engine}.Dockerfile and tag it"


def run_group_one(live: Live) -> dict[str, Cell]:
    """L1-L8 and L11 on one deployment."""
    ids = ("L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8", "L11")
    if (missing := _unbuilt_image(live)):
        return {i: Cell(SKIP, missing) for i in ids}
    phases: set[str] = set()
    try:
        dep_id = live.launch()
    except spec_sweep.SweepError as exc:
        kind = REFUSED if "runtime" in str(exc) or "placed" in str(exc) else FAIL
        return {i: Cell(kind, str(exc)) for i in ids}
    cells: dict[str, Cell] = {}
    try:
        try:
            row = live.wait_ready(dep_id, phases)
            time.sleep(2.0)  # the gateway's list of what is serving is up to a second old
        except spec_sweep.SweepError as exc:
            return _failed_cells(ids, f"L1: {exc}")
        found = live.container_of(dep_id)
        name = found[0] if found else None
        lines = live.logs(dep_id, 500)
        missing = [p for p in _PHASES_WANTED if p not in phases]
        # `starting` can be shorter than one poll (llama.cpp and the tts
        # server bind their port within a second of loading); the engine's own
        # starting marker in the log is the proof the phase existed.
        if missing == ["starting"] and any(
            m in line for line in lines for m in live.spec.markers.starting
        ):
            cells["L1"] = Cell(PASS, f"phases {sorted(phases)}; starting shorter than one poll, marker in the log")
        elif missing:
            cells["L1"] = Cell(FAIL, f"ready, but /api/activity never showed {missing} (saw {sorted(phases)})")
        else:
            cells["L1"] = Cell(PASS, f"phases {sorted(phases)}")
        cells.update(_read_cells(live, _backend_origin(row), row["served_name"], lines, name, True))
        cells["L11"] = l11_stop(live, dep_id, found[1] if found else None)
    finally:
        spec_sweep.stop(live.origin, dep_id)
    return cells


def l11_stop(live: Live, dep_id: str, workload_id: str | None) -> Cell:
    row = live.stop(dep_id)
    if row.get("state") != "stopped":
        return Cell(FAIL, f"record is {row.get('state')} after DELETE: {row.get('last_error')}")
    if live.container_of(dep_id) is not None:
        return Cell(FAIL, "the container is still there after the stop")
    agent = live.local_agent()
    if agent is None:
        return Cell(SKIP, "record stopped and container gone, but no agent token: pass --data-dir")
    if not workload_id:
        return Cell(FAIL, "no workload label was read off the container before the stop")
    status, _ = agent.call(f"/agent/workloads/{workload_id}")
    return Cell(PASS) if status == 404 else Cell(FAIL, f"GET /agent/workloads/{workload_id} answered {status}")


#: L9: the option launches, each asserting its flag reached ``Config.Cmd``.
OPTION_LAUNCHES: dict[str, list[tuple[str, dict, list[str]]]] = {
    "vllm": [
        ("kv_dtype=fp8", {"kv_dtype": "fp8"}, ["--kv-cache-dtype", "fp8"]),
        ("enforce_eager", {"enforce_eager": True}, ["--enforce-eager"]),
        ("cudagraph_capture_sizes", {"cudagraph_capture_sizes": [1, 2, 4]}, ["--cudagraph-capture-sizes"]),
        ("prefix_caching=false", {"engine_options": {"prefix_caching": False}}, ["--no-enable-prefix-caching"]),
        ("tool_call_parser=hermes", {"engine_options": {"tool_call_parser": "hermes"}}, ["--tool-call-parser", "hermes"]),
        ("speculative ngram k=3", {"speculative": {"method": "ngram", "num_speculative_tokens": 3}},
         ["--speculative-config"]),
    ],
    "sglang": [("max_concurrent_seqs=4", {"concurrency": 4}, ["--max-running-requests", "4"])],
    "llamacpp": [("context 2048 x seqs 2", {"context": 2048, "concurrency": 2}, ["--ctx-size", "4096"])],
    "tts": [("max_concurrent_seqs=1", {"concurrency": 1}, ["--max-num-seqs", "1"])],
    "ds4": [("max_concurrent_seqs=2", {"concurrency": 2}, ["--batched-session", "2"])],
}
_TOOLS = [{"type": "function", "function": {"name": "get_weather", "description": "Weather for a city",
           "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]


def _tool_call_works(live: Live, served: str) -> str | None:
    body = {"model": served, "max_tokens": 128, "tools": _TOOLS, "tool_choice": "auto",
            "messages": [{"role": "user", "content": "What is the weather in Paris? Use the tool."}]}
    status, parsed, text = _post_json(live.origin + "/v1/chat/completions", body,
                                     {"Authorization": f"Bearer {live.api_key}"})
    if status != 200 or not parsed:
        return f"tool request answered {status}: {text[:100]!r}"
    message = (parsed.get("choices") or [{}])[0].get("message") or {}
    return None if message.get("tool_calls") else "no tool_calls in the answer"


def run_option_launches(live: Live) -> dict[str, Cell]:
    cells: dict[str, Cell] = {}
    if (missing := _unbuilt_image(live)):
        return {"L9": Cell(SKIP, missing)}
    for label, over, want in OPTION_LAUNCHES[live.engine]:
        key = f"L9/{label}"
        try:
            dep_id = live.launch(**over)
        except spec_sweep.SweepError as exc:
            cells[key] = Cell(FAIL, str(exc))
            continue
        try:
            row = live.wait_ready(dep_id)
            found = live.container_of(dep_id)
            rc, out = docker("inspect", "--format", "{{json .Config.Cmd}}", found[0]) if found else (1, "")
            cmd = json.loads(out) if not rc else []
            if any(t not in cmd for t in want):
                cells[key] = Cell(FAIL, f"{want} not in Config.Cmd {cmd[-12:]}")
            elif label == "tool_call_parser=hermes" and (reason := _tool_call_works(live, row["served_name"])):
                cells[key] = Cell(FAIL, reason)
            elif label.startswith("context 2048") and not any(
                    "n_ctx_slot = 2048" in line for line in live.logs(dep_id, 2000)):
                cells[key] = Cell(FAIL, "the log never printed n_ctx_slot = 2048")
            else:
                cells[key] = Cell(PASS)
        except spec_sweep.SweepError as exc:
            cells[key] = Cell(FAIL, str(exc))
        finally:
            spec_sweep.stop(live.origin, dep_id)
    return cells


def _engine_pid(live: Live, name: str, workload_id: str | None) -> int | None:
    """The engine's host PID. The engine is PID 1 of its container (nothing
    wraps it: no `sleep infinity`, no shell), so docker's `State.Pid` IS the
    engine, and killing it is the engine dying -- a child worker's death would
    be the engine's own clean exit instead. The agent's process table must
    agree (it attributes the PID by label); a disagreement is reported."""
    rc, out = docker("inspect", "--format", "{{.State.Pid}}", name)
    pid = int(out) if not rc and out.isdigit() and int(out) > 0 else None
    agent = live.local_agent()
    if agent is not None and workload_id and pid:
        status, payload = agent.call("/agent/processes")
        if status == 200 and isinstance(payload, dict):
            labelled = {int(p["pid"]) for p in payload.get("processes") or []
                        if p.get("workload_id") == workload_id}
            if labelled and pid not in labelled:
                live.say(f"agent attributes {sorted(labelled)[:4]} to {workload_id}, docker says PID 1 is {pid}")
    return pid


def run_kill(live: Live) -> dict[str, Cell]:
    if (missing := _unbuilt_image(live)):
        return {"L10": Cell(SKIP, missing)}
    try:
        dep_id = live.launch()
    except spec_sweep.SweepError as exc:
        return {"L10": Cell(FAIL, str(exc))}
    try:
        live.wait_ready(dep_id)
        found = live.container_of(dep_id)
        if not found:
            return {"L10": Cell(FAIL, "no container carries the deployment label")}
        pid = _engine_pid(live, found[0], found[1])
        if not pid:
            return {"L10": Cell(FAIL, "could not find the engine's PID")}
        os.kill(pid, signal.SIGKILL)
        deadline = time.time() + 15.0
        row = {}
        while time.time() < deadline:
            row = spec_sweep._call(live.origin, f"/api/deployments/{dep_id}")
            if row.get("state") == "failed":
                break
            time.sleep(1.0)
        if row.get("state") != "failed":
            return {"L10": Cell(FAIL, f"record is {row.get('state')} 15 s after SIGKILL")}
        problems = []
        if "137" not in str(row.get("last_error") or ""):
            problems.append(f"last_error does not name exit code 137: {str(row.get('last_error'))[:100]!r}")
        gone = time.time() + 60
        while time.time() < gone and live.container_of(dep_id) is not None:
            time.sleep(2.0)
        if live.container_of(dep_id) is not None:
            problems.append("the container is still there after the post-mortem")
        if live.data_dir is not None:
            archive = live.data_dir / "failed-launches"
            hits = list(archive.glob(f"*{dep_id}*")) if archive.is_dir() else []
            if not hits:
                problems.append(f"no archive under {archive}")
        return {"L10": Cell(FAIL, "; ".join(problems)) if problems else Cell(PASS)}
    except spec_sweep.SweepError as exc:
        return {"L10": Cell(FAIL, str(exc))}
    finally:
        spec_sweep.stop(live.origin, dep_id)


def _profile_body(row: dict) -> dict:
    """The launch body the saved record reproduces -- the API row's half of
    ``relaunch.launch_request_from`` (that one takes the decoded record, which
    a client does not have). The opt-ins travel too: a tts checkpoint relaunched
    without ``trust_remote_code`` is a launch that dies at load."""
    plan = row.get("plan") or {}
    body = {"model_id": row.get("model_id"), "served_name": row.get("served_name"),
            "runtime": row.get("runtime"), "context": row.get("context_length"),
            "concurrency": row.get("max_concurrent_seqs"), "node_ids": list(row.get("node_ids") or [])}
    degrees = {k: plan.get(k) for k in ("tensor_parallel", "pipeline_parallel", "expert_parallel", "data_parallel")}
    if all(isinstance(v, int) for v in degrees.values()):
        body["parallelism"] = degrees
    for flag in ("trust_remote_code", "enforce_eager"):
        if row.get(flag):
            body[flag] = True
    if row.get("kv_dtype"):
        body["kv_dtype"] = row["kv_dtype"]
    if row.get("cudagraph_capture_sizes"):
        body["cudagraph_capture_sizes"] = list(row["cudagraph_capture_sizes"])
    return body


def run_relaunch(live: Live) -> dict[str, Cell]:
    if (missing := _unbuilt_image(live)):
        return {"L12": Cell(SKIP, missing)}
    try:
        first = live.launch()
    except spec_sweep.SweepError as exc:
        return {"L12": Cell(FAIL, str(exc))}
    second = None
    try:
        row = live.wait_ready(first)
        port = _backend_origin(row).rsplit(":", 1)[-1]
        live.stop(first)
        saved = spec_sweep._call(live.origin, f"/api/deployments/{first}")
        second = spec_sweep._call(live.origin, "/api/deployments", body=_profile_body(saved), method="POST")
        second_id = second.get("deployment_id") or (second.get("deployment") or {}).get("deployment_id")
        second = second_id
        again = live.wait_ready(second_id)
        new_port = _backend_origin(again).rsplit(":", 1)[-1]
        return {"L12": Cell(PASS, f"port {port} -> {new_port}")}
    except spec_sweep.SweepError as exc:
        return {"L12": Cell(FAIL, str(exc))}
    finally:
        spec_sweep.stop(live.origin, first)
        if second:
            spec_sweep.stop(live.origin, second)


def run_tp2(live: Live) -> dict[str, Cell]:
    if len(live.node_ids) < 2:
        return {"L13": Cell(SKIP, "needs --nodes a,b")}
    if not live.spec.shards:
        return {"L13": Cell(REFUSED, flags.sharding_refusal(live.engine, 2, 1) or "")}
    agents = [live.agents.get(n) for n in live.node_ids[:2]]
    if any(a is None for a in agents):
        return {"L13": Cell(SKIP, f"no agent token for {live.node_ids[:2]}: pass --data-dir")}
    try:
        dep_id = live.launch(parallelism={"tensor_parallel": 2, "pipeline_parallel": 1})
    except spec_sweep.SweepError as exc:
        return {"L13": Cell(FAIL, str(exc))}
    try:
        live.wait_ready(dep_id)
        found = live.container_of(dep_id)
        if not found:
            return {"L13": Cell(FAIL, "no rank-0 container on this node")}
        workload_id = found[1]
        problems = []
        for agent in agents:
            status, _ = agent.call(f"/agent/workloads/{workload_id}")
            if status != 200:
                problems.append(f"{agent.node_id} has no row for {workload_id}")
        status, cmd = agents[1].call(f"/agent/workloads/{workload_id}/command?rank=1")
        argv = (cmd or {}).get("argv") if isinstance(cmd, dict) else None
        marker = ["--headless"] if live.engine == "vllm" else ["--node-rank", "1"]
        if not argv or any(t not in argv for t in marker):
            problems.append(f"rank 1 argv lacks {marker}: {argv}")
        live.stop(dep_id)
        for agent in agents:
            status, _ = agent.call(f"/agent/workloads/{workload_id}")
            if status != 404:
                problems.append(f"{agent.node_id} still answers {status} for {workload_id} after the stop")
        return {"L13": Cell(FAIL, "; ".join(problems)) if problems else Cell(PASS)}
    except spec_sweep.SweepError as exc:
        return {"L13": Cell(FAIL, str(exc))}
    finally:
        spec_sweep.stop(live.origin, dep_id)


def run_live(live: Live) -> dict[str, Cell]:
    from tests.Drate_infrince_data.function_cases import run_functions  # it asks with a `Live`

    cells = run_group_one(live)
    cells.update(run_option_launches(live))
    cells.update(run_kill(live))
    cells.update(run_relaunch(live))
    cells.update(run_tp2(live))
    cells.update(run_functions(live))
    return cells

