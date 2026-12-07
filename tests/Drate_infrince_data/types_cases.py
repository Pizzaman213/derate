"""``tests/Drate_infrince.py --types``: every model type, launched, loaded and
inferred through a coordinator whose engines are the stub engine.

The live matrix (``live_cases.py``) holds one model per ENGINE to the
launcher's contract. This one holds one model per TYPE -- dense, quantized
(GPTQ, AWQ), mixture of experts, vision, an embedding checkpoint,
transcription, speech, GGUF -- to the path every type takes from the launch
button to an answer: the coordinator accepts or refuses it, the launch shows
its phases on ``/api/activity``, it reaches READY, ``/v1/models`` lists it
under the right modality, the gateway routes each of the type's endpoints to
it (and refuses the wrong ones with ``wrong_modality``), and a stop removes
its container. One more row asks an engine to die at load and holds the
failure to the engine's own fatal marker.

Run it against a stub-engine bed, never a live coordinator: the stub answers
in seconds, so a whole sweep is a few minutes, and what it proves is derate's
side of every type. That the reply came from THIS model's container is
proved too -- the stub reads the launch's weights off the mounted cache and
names the checkpoint's architecture in every answer -- but nothing here says
a real engine can serve the checkpoint; ``--live`` on real images does that.

    .omp/skills/derate-testbed/testbed.sh stub
    TESTBED_ENGINE_IMAGE=derate-local/stub-engine:latest .omp/skills/derate-testbed/testbed.sh up
    python3 -m tests.Drate_infrince --types --origin http://localhost:18690
"""

from __future__ import annotations

import io
import json
import time
import uuid
import wave
from dataclasses import dataclass, field
from pathlib import Path

from backend.models.Drate_infrince.engines import spec_for
from backend.serving.gateway.restart import MAX_RESTART_ATTEMPTS, RESTART_BACKOFF_S
from tests import spec_sweep
from tests.Drate_infrince_data.access import LiveError, docker, raw
from tests.Drate_infrince_data.cases import FAIL, PASS, REFUSED, SKIP, Cell

#: The stub's mark on every answer (``derate_stub.reply_for``). A reply without
#: it came from something else -- a real engine, a provider -- and the sweep
#: refuses to read anything into it.
STUB_MARK = "stub "
READY_TIMEOUT_S = 600.0
STOP_TIMEOUT_S = 120.0
COLUMNS = ("launch", "phases", "ready", "listed", "infer", "routing", "stop")
STUB_ENGINES = ("vllm", "sglang", "llamacpp", "tts")
#: The table, shared with the UI walk (src/check/launchwalk.mjs) so the two
#: launch the same models.
TYPES_JSON = Path(__file__).resolve().parent / "types.json"


@dataclass(frozen=True)
class ModelType:
    id: str
    title: str
    model: str
    runtime: str
    modality: str
    #: What to send once it is READY, in order: chat, stream, completions,
    #: embeddings, vision, transcribe, voices, speak.
    requests: tuple[str, ...]
    trust_remote_code: bool = False
    #: The launch body's own string (`extra_args` is one string of tokens).
    extra_args: str = ""
    #: Per type where the model's window is shorter: the gate refuses past it.
    context: int = 2048
    #: The row expects the launch to FAIL with the engine's fatal marker.
    dies: bool = False
    #: The coordinator's own refusal for this type, where it refuses by design.
    refused: str = ""


def load_types() -> tuple[ModelType, ...]:
    rows = json.loads(TYPES_JSON.read_text())["types"]
    return tuple(ModelType(**{**row, "requests": tuple(row["requests"])}) for row in rows)


TYPES: tuple[ModelType, ...] = load_types()

#: The endpoint each modality must be refused on, to prove the router reads it.
_WRONG_ENDPOINT = {"text": "/v1/audio/speech", "speech": "/v1/chat/completions",
                   "transcription": "/v1/chat/completions"}


def type_ids() -> tuple[str, ...]:
    return tuple(t.id for t in TYPES)


def chosen(arg: str) -> tuple[ModelType, ...]:
    if not arg:
        return TYPES
    wanted = [a.strip() for a in arg.split(",") if a.strip()]
    unknown = [w for w in wanted if w not in type_ids()]
    if unknown:
        raise SystemExit(f"--types: {', '.join(unknown)} is not one of {', '.join(type_ids())}")
    return tuple(t for t in TYPES if t.id in wanted)


# --------------------------------------------------------------------------
# The coordinator
# --------------------------------------------------------------------------


def require_stub_engines(origin: str) -> None:
    """Refuse a coordinator any of whose engines is not the stub. This sweep
    launches eleven models back to back; on real images that is an hour of
    GPU, several of them would not fit beside each other, and on the live
    coordinator they would be somebody's real deployments."""
    runtimes = spec_sweep._call(origin, "/api/runtimes")
    rows = runtimes.get("runtimes", runtimes) if isinstance(runtimes, dict) else runtimes
    real = sorted(f"{r.get('name')}={r.get('image')}" for r in rows
                  if r.get("name") in STUB_ENGINES and "stub-engine" not in str(r.get("image")))
    if real:
        raise LiveError(
            f"{origin} launches real images ({', '.join(real)}), not the stub engine. Start a bed with "
            "TESTBED_ENGINE_IMAGE=derate-local/stub-engine:latest (.omp/skills/derate-testbed/SKILL.md)."
        )


def _derate_containers() -> set[str]:
    code, out = docker("ps", "-a", "--filter", "label=io.derate.workload", "--format", "{{.Names}}")
    return set(out.split()) if code == 0 else set()


def _deployment(origin: str, dep_id: str) -> dict:
    return spec_sweep._call(origin, f"/api/deployments/{dep_id}")


@dataclass
class Seen:
    """What one launch showed while it was watched."""

    #: derate's containers that existed before the launch, never its own.
    before: set[str]
    phases: list[str] = field(default_factory=list)
    fractions: set[float] = field(default_factory=set)
    #: Its own containers, collected while it ran: a launch that dies is
    #: torn down before anyone could look afterwards.
    containers: set[str] = field(default_factory=set)


def _watch(origin: str, dep_id: str, seen: Seen) -> dict:
    """Poll the record and ``/api/activity`` once a second until the launch
    ends one way or the other; the phases in the order they were first seen."""
    deadline = time.monotonic() + READY_TIMEOUT_S
    while time.monotonic() < deadline:
        for row in spec_sweep._call(origin, "/api/activity").get("launches") or []:
            if row.get("deployment_id") != dep_id:
                continue
            if row.get("phase") and row["phase"] not in seen.phases:
                seen.phases.append(row["phase"])
            if row.get("fraction") is not None:
                seen.fractions.add(round(float(row["fraction"]), 3))
        seen.containers |= _derate_containers() - seen.before
        dep = _deployment(origin, dep_id)
        if dep.get("state") in ("ready", "failed", "stopped"):
            return dep
        time.sleep(1.0)
    return _deployment(origin, dep_id)


def _stop(origin: str, dep_id: str) -> dict:
    spec_sweep.stop(origin, dep_id)
    deadline = time.monotonic() + STOP_TIMEOUT_S
    while time.monotonic() < deadline:
        dep = _deployment(origin, dep_id)
        if dep.get("state") in ("stopped", "failed"):
            return dep
        time.sleep(1.0)
    return _deployment(origin, dep_id)


#: The restart policy's own budget and back-off (gateway/restart.py): a launch
#: that dies is relaunched this many times under the same served name. The
#: wait is the back-off plus each relaunch's own short life.
RELAUNCH_WAIT_S = sum(RESTART_BACKOFF_S) + 120.0


def _relaunches(origin: str, served: str, first: str, seen: Seen) -> Cell:
    """Wait out the restart policy on a launch that dies, then hold it to its
    budget: exactly ``MAX_RESTART_ATTEMPTS`` relaunches, each ending, and then
    nothing. Until that is over, a relaunch of the same model is running, and
    the next launch of it would be refused as already deployed."""
    deadline = time.monotonic() + RELAUNCH_WAIT_S
    while True:
        rows = [r for r in spec_sweep._call(origin, "/api/deployments")
                if r.get("served_name") == served and r.get("deployment_id") != first]
        seen.containers |= _derate_containers() - seen.before
        settled = all(r.get("state") in ("failed", "stopped") for r in rows)
        if (len(rows) >= MAX_RESTART_ATTEMPTS and settled) or time.monotonic() > deadline:
            break
        time.sleep(2.0)
    states = [r.get("state") for r in rows]
    if len(rows) == MAX_RESTART_ATTEMPTS and settled:
        return Cell(PASS, f"relaunched {len(rows)} times, each {', '.join(states)}, then left alone")
    return Cell(FAIL, f"wanted {MAX_RESTART_ATTEMPTS} relaunches that each end; saw {len(rows)}: {states}")


def _gone(names: set[str], timeout: float = 60.0) -> set[str]:
    """Which of *names* are still on this docker host after *timeout*."""
    deadline = time.monotonic() + timeout
    left = names & _derate_containers()
    while left and time.monotonic() < deadline:
        time.sleep(2.0)
        left = names & _derate_containers()
    return left


# --------------------------------------------------------------------------
# Requests
# --------------------------------------------------------------------------


def _post(origin: str, path: str, body: dict) -> tuple[int, dict, bytes]:
    return raw(origin + path, headers={"content-type": "application/json"},
               body=json.dumps(body).encode(), timeout=60.0)


def _json(data: bytes) -> dict:
    try:
        parsed = json.loads(data)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)
    return out.getvalue()


def _multipart(fields: dict[str, str], filename: str, data: bytes) -> tuple[str, bytes]:
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
             for k, v in fields.items()]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                 "Content-Type: audio/wav\r\n\r\n".encode() + data + b"\r\n")
    return f"multipart/form-data; boundary={boundary}", b"".join(parts) + f"--{boundary}--\r\n".encode()


def _request(origin: str, kind: str, served: str, arch: str) -> str | None:
    """None when *kind* answered as it must, else what was wrong."""
    said = f"type sweep {kind} {uuid.uuid4().hex[:6]}"
    if kind in ("chat", "vision", "transcribe") and not arch:
        # Without it a reply cannot be tied to this checkpoint's container.
        return "the launch log named no architecture to hold the reply to"
    if kind in ("chat", "vision"):
        content: object = said
        if kind == "vision":
            content = [{"type": "text", "text": said},
                       {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]
        status, _, data = _post(origin, "/v1/chat/completions",
                                {"model": served, "max_tokens": 64, "messages": [{"role": "user", "content": content}]})
        body = _json(data)
        text = (((body.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        if status != 200:
            return f"chat answered {status}: {data[:160]!r}"
        missing = [w for w in (STUB_MARK, served, arch, said) if w not in text]
        if kind == "vision" and "1 image(s)" not in text:
            missing.append("1 image(s)")
        if missing:
            return f"reply {text!r} lacks {missing}"
        if not (body.get("usage") or {}).get("prompt_tokens"):
            return "no usage.prompt_tokens"
        return None
    if kind == "stream":
        status, _, data = _post(origin, "/v1/chat/completions",
                                {"model": served, "stream": True, "max_tokens": 64,
                                 "messages": [{"role": "user", "content": said}]})
        frames = [line[6:] for line in data.decode("utf-8", "replace").splitlines() if line.startswith("data: ")]
        text = "".join(((_json(f.encode()).get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                       for f in frames if f != "[DONE]")
        if status != 200 or len(frames) < 3 or frames[-1] != "[DONE]":
            return f"stream answered {status} with {len(frames)} frame(s), last {frames[-1:]}"
        return None if said in text and STUB_MARK in text else f"streamed text {text!r} lacks the echo"
    if kind == "completions":
        status, _, data = _post(origin, "/v1/completions", {"model": served, "prompt": said, "max_tokens": 64})
        text = ((_json(data).get("choices") or [{}])[0].get("text") or "")
        return None if status == 200 and said in text else f"completions answered {status}: {text!r}"
    if kind == "embeddings":
        status, _, data = _post(origin, "/v1/embeddings", {"model": served, "input": [said, said, "other"]})
        rows = _json(data).get("data") or []
        if status != 200 or len(rows) != 3:
            return f"embeddings answered {status} with {len(rows)} row(s): {data[:160]!r}"
        a, b, c = (r.get("embedding") for r in rows)
        if not a or a != b or a == c:
            return "embeddings are not deterministic per input"
        return None
    if kind == "transcribe":
        ctype, body = _multipart({"model": served}, "clip.wav", _wav())
        status, _, data = raw(origin + "/v1/audio/transcriptions", headers={"content-type": ctype},
                              body=body, timeout=60.0)
        text = _json(data).get("text") or ""
        want = f"heard {len(_wav())} bytes"
        return None if status == 200 and want in text and arch in text else f"transcription answered {status}: {data[:200]!r}"
    if kind == "voices":
        status, _, data = raw(f"{origin}/v1/audio/voices?model={served}", timeout=30.0)
        ids = [v.get("id") for v in _json(data).get("data") or []]
        return None if status == 200 and ids else f"voices answered {status}: {data[:160]!r}"
    if kind == "speak":
        status, _, data = raw(f"{origin}/v1/audio/voices?model={served}", timeout=30.0)
        voice = ((_json(data).get("data") or [{}])[0]).get("id")
        status, headers, audio = _post(origin, "/v1/audio/speech",
                                       {"model": served, "input": said, "voice": voice, "response_format": "wav"})
        if status != 200 or not audio.startswith(b"RIFF") or len(audio) < 1024:
            return f"speech answered {status}, {len(audio)} byte(s) starting {audio[:8]!r}"
        return None
    return f"unknown request kind {kind!r}"


def _wrong_endpoint(origin: str, kind: ModelType, served: str) -> str | None:
    path = _WRONG_ENDPOINT[kind.modality]
    body = ({"model": served, "input": "x", "voice": "x"} if path.endswith("speech")
            else {"model": served, "messages": [{"role": "user", "content": "x"}]})
    status, _, data = _post(origin, path, body)
    code = (_json(data).get("error") or {}).get("code") or (_json(data).get("error") or {}).get("type")
    if status == 400 and "wrong_modality" in data.decode("utf-8", "replace"):
        return None
    return f"POST {path} for a {kind.modality} model answered {status} ({code}): {data[:160]!r}"


# --------------------------------------------------------------------------
# One row
# --------------------------------------------------------------------------


def run_type(origin: str, kind: ModelType, nodes: list[str]) -> dict[str, Cell]:
    cells: dict[str, Cell] = {}
    # A launch that dies is relaunched under its served name, and the restart
    # budget is kept per name for the coordinator's life: a fresh name per
    # run is what makes the relaunch count this run's own.
    served = f"stub-{kind.id}" + (f"-{uuid.uuid4().hex[:4]}" if kind.dies else "")
    seen = Seen(before=_derate_containers())
    body: dict = {"model_id": kind.model, "runtime": kind.runtime, "context": kind.context, "concurrency": 1,
                  "target": "throughput", "served_name": served}
    if nodes:
        body["node_ids"] = list(nodes)
    if kind.trust_remote_code:
        body["trust_remote_code"] = True
    if kind.extra_args:
        body["extra_args"] = kind.extra_args
    try:
        row = spec_sweep._call(origin, "/api/deployments", body=body, method="POST")
    except spec_sweep.SweepError as exc:
        # A refusal is the coordinator's verdict, printed whole; never a PASS.
        cells["launch"] = Cell(REFUSED, str(exc))
        return cells
    dep_id = row.get("deployment_id") or (row.get("deployment") or {}).get("deployment_id")
    if not dep_id:
        cells["launch"] = Cell(FAIL, f"POST /api/deployments answered without a deployment_id: {row}")
        return cells
    cells["launch"] = Cell(PASS, dep_id)
    started = time.monotonic()
    try:
        dep = _watch(origin, dep_id, seen)
        took = time.monotonic() - started
        cells["phases"] = _phases_cell(kind, seen.phases, seen.fractions)
        if kind.dies:
            cells["ready"] = _death_cell(kind, dep)
            for col in ("listed", "infer", "routing"):
                cells[col] = Cell(SKIP, "a launch meant to die serves nothing")
            return cells
        if dep.get("state") != "ready":
            cells["ready"] = Cell(FAIL, f"{dep.get('state')} after {took:.0f}s: {(dep.get('last_error') or '')[:300]}")
            return cells
        cells["ready"] = Cell(PASS, f"{took:.0f}s")
        cells["listed"] = _listed_cell(origin, kind, served)
        arch = _architecture(origin, kind, served)
        problems = [f"{r}: {p}" for r in kind.requests if (p := _request(origin, r, served, arch))]
        cells["infer"] = Cell(FAIL, "; ".join(problems)) if problems else Cell(PASS, ", ".join(kind.requests))
        wrong = _wrong_endpoint(origin, kind, served)
        cells["routing"] = Cell(FAIL, wrong) if wrong else Cell(PASS, f"{_WRONG_ENDPOINT[kind.modality]} refused")
    finally:
        end = _stop(origin, dep_id)
        relaunched = _relaunches(origin, served, dep_id, seen) if kind.dies else None
        mine = seen.containers | (_derate_containers() - seen.before)
        left = _gone(mine)
        ok = (end.get("state") in ("stopped", "failed") and bool(mine) and not left
              and (relaunched is None or relaunched.status == PASS))
        cells["stop"] = Cell(PASS if ok else FAIL,
                             f"{end.get('state')}; {len(mine)} container(s) seen"
                             + (f", still present: {sorted(left)}" if left else ", all removed")
                             + (f"; {relaunched.detail}" if relaunched else ""))
    return cells


def _phases_cell(kind: ModelType, phases: list[str], fractions: set[float]) -> Cell:
    want = ["loading"] if kind.dies else ["loading", "starting"]
    seen = [p for p in phases if p in want]
    if seen != want:
        return Cell(FAIL, f"/api/activity showed {phases or 'nothing'}, wanted {want} in order")
    counts = bool(spec_for(kind.runtime).markers.shards_re)
    if counts and not kind.dies and 1.0 not in fractions:
        return Cell(FAIL, f"{kind.runtime} counts shards and no fraction reached 1.0 (saw {sorted(fractions)})")
    note = f", fraction {sorted(fractions)}" if fractions else ""
    return Cell(PASS, " -> ".join(phases) + note)


def _death_cell(kind: ModelType, dep: dict) -> Cell:
    error = dep.get("last_error") or ""
    marker = next((m for m in spec_for(kind.runtime).markers.fatal if m in error), None)
    if dep.get("state") == "failed" and marker:
        return Cell(PASS, f"failed with the engine's own marker {marker!r}")
    return Cell(FAIL, f"wanted failed with a fatal marker, got {dep.get('state')}: {error[:300]}")


#: The gateway's route index is rebuilt at most once per `index_ttl_s` (1 s):
#: a READY record can sit in the index's pending list for that long, and /v1
#: answers 503 "not ready to serve. Current state: ready" meanwhile. The lag is
#: measured and printed, never hidden; past this it is a FAIL.
LISTED_WITHIN_S = 3.0


def _listed_cell(origin: str, kind: ModelType, served: str) -> Cell:
    started = time.monotonic()
    while True:
        status, _, data = raw(origin + "/v1/models", timeout=30.0)
        row = next((m for m in _json(data).get("data") or [] if m.get("id") == served), None)
        lag = time.monotonic() - started
        if (status == 200 and row is not None) or lag > LISTED_WITHIN_S:
            break
        time.sleep(0.2)
    if status != 200 or row is None:
        return Cell(FAIL, f"/v1/models ({status}) still does not list {served} {lag:.1f}s after READY")
    if row.get("modality") != kind.modality:
        return Cell(FAIL, f"/v1/models lists {served} as {row.get('modality')!r}, wanted {kind.modality!r}")
    return Cell(PASS, f"{served} as {kind.modality}, routable {lag:.1f}s after READY")


def _architecture(origin: str, kind: ModelType, served: str) -> str:
    """The checkpoint's architecture as the stub read it, off its own launch
    log -- the one fact a reply must carry to prove which container spoke."""
    if kind.runtime == "llamacpp":
        return "gguf"
    rows = spec_sweep._call(origin, "/api/deployments")
    dep = next((r for r in rows if r.get("served_name") == served and r.get("state") == "ready"), {})
    lines = spec_sweep._call(origin, f"/api/deployments/{dep.get('deployment_id')}/logs?tail=200").get("lines") or []
    for line in lines:
        for mark in ("Resolved architecture: ", "avail mem=100.00 GB ("):
            if mark in str(line):
                return str(line).split(mark, 1)[1].rstrip(")").strip()
    return ""


def run_types(origin: str, arg: str, nodes: list[str]) -> dict[str, dict[str, Cell]]:
    from tests.Drate_infrince_data.access import sign_in

    origin = origin.rstrip("/")
    kinds = chosen(arg)
    sign_in(origin)
    require_stub_engines(origin)
    table: dict[str, dict[str, Cell]] = {}
    for kind in kinds:
        print(f"\n== {kind.id}: {kind.title} ({kind.model}, {kind.runtime})", flush=True)
        started = time.monotonic()
        try:
            cells = run_type(origin, kind, nodes)
        except Exception as exc:  # a bug in the sweep itself, not a verdict
            cells = {"launch": Cell(FAIL, f"sweep raised {type(exc).__name__}: {exc}")}
        for col in COLUMNS:
            cells.setdefault(col, Cell(SKIP, "not reached"))
        table[kind.id] = {col: cells[col] for col in COLUMNS}
        print(f"   {kind.id}: {time.monotonic() - started:.0f}s", flush=True)
    return table
