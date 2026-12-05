"""A stub inference engine: answers like vllm, sglang, llama.cpp or derate's tts
server, and runs no model.

It exists so the Drate_infrince launcher, the gateway and the UI can be driven
end to end -- every engine, every model type -- without a GPU doing inference
and without a 24 GB image per engine. The launcher starts it exactly as it
starts the real thing: the same argv (``vllm serve <model> ...``,
``python3 -m sglang.launch_server ...``, ``llama-server -m ...``,
``python3 -m control_plane.runtimes.tts ...``), the engine as PID 1, the HF
cache at ``/cache/huggingface`` with ``HF_HUB_OFFLINE=1``. The image
(``Dockerfile`` beside this file) puts a shim at each of those names.

What it does that the real engine does:

- reads the model the launch prepared off the mounted cache (``config.json``'s
  ``architectures``, the safetensors shard count, a GGUF's magic) and dies
  with the engine's own fatal marker when it is not there -- the cache mount
  and the weights download are tested, not assumed;
- prints the engine's own startup markers (the strings in
  ``engines/<name>/__init__.py::MARKERS``, read off real launches) with a
  shard count, paced so the UI's phases are visible, and only then binds;
- serves ``/health``, ``/metrics``, ``/v1/models`` and the ``/v1`` endpoint
  family of every modality, with the engine's runtime key enforced where the
  real engine enforces one.

What it does not do is infer. Every reply says ``stub <engine>``, names the
served model and its architecture, and echoes what it was sent, so a caller
can prove WHICH container answered and what reached it -- never that a model
produced it.

Test-only flags, passed through ``extra_args`` (the real engine would refuse
them, which is the point -- they never reach a real image):

    --stub-fault=fatal     print the loading lines, then the engine's fatal
                           marker, and exit 1
    --stub-load-s=N        seconds spent "loading" (default 6)
    --stub-start-s=N       seconds spent "starting" (default 4)

Standard library only: it runs in ``python:3.12-slim`` as whatever uid owns
the HF cache, with ``HOME=/tmp``.
"""

from __future__ import annotations

import email.parser
import email.policy
import glob
import hashlib
import io
import json
import math
import os
import signal
import struct
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENGINES = ("vllm", "sglang", "llamacpp", "tts")

#: Where each engine reads its runtime key. llama.cpp is launched without one.
KEY_ENV = {"vllm": "VLLM_API_KEY", "sglang": "SGLANG_API_KEY", "tts": "DERATE_TTS_API_KEY"}

#: The first line each engine prints when it is dying, as its MARKERS name it.
FATAL_LINE = {
    "vllm": "(EngineCore pid=107) ERROR [core.py:1000] EngineCore failed to start.",
    "sglang": "[2026-12-04 00:00:00] Received sigquit from a child process. It usually means the child failed.",
    "llamacpp": "0.00.010.000 E srv    load_model: exiting due to model loading error",
    "tts": "fatal: the speech server failed to start.",
}

VOICES = ("stub-alloy", "stub-echo", "stub-nova")
SAMPLE_RATE = 24000


# --------------------------------------------------------------------------
# argv
# --------------------------------------------------------------------------


def parse_flags(args: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """``(positionals, {flag: values})``. A flag's values are the tokens up to
    the next flag; ``--a=b`` is ``{--a: [b]}``; a bare flag maps to ``[]``.
    Unknown flags are kept, never refused: the stub must survive every flag
    the renderer emits."""
    positionals: list[str] = []
    flags: dict[str, list[str]] = {}
    current: str | None = None
    for token in args:
        if token.startswith("-") and not _is_number(token):
            name, eq, value = token.partition("=")
            flags[name] = [value] if eq else []
            current = None if eq else name
        elif current is not None:
            flags[current].append(token)
        else:
            positionals.append(token)
    return positionals, flags


def _is_number(token: str) -> bool:
    try:
        float(token)
    except ValueError:
        return False
    return True


class Launch:
    """What one argv asked for, read the way each engine reads it."""

    def __init__(self, engine: str, args: list[str]) -> None:
        if engine not in ENGINES:
            raise SystemExit(f"stub: unknown engine {engine!r}")
        self.engine = engine
        positionals, flags = parse_flags(args)
        if engine == "vllm" and positionals[:1] == ["serve"]:
            positionals = positionals[1:]
        model_flag = {"vllm": None, "sglang": "--model-path", "llamacpp": "-m", "tts": "--model"}[engine]
        model = _first(flags, model_flag) if model_flag else (positionals[0] if positionals else "")
        if not model:
            raise SystemExit(f"stub {engine}: no model on the command line")
        self.model = model
        self.served = _first(flags, "--alias" if engine == "llamacpp" else "--served-model-name") or model
        self.host = _first(flags, "--host") or "0.0.0.0"
        self.port = int(_first(flags, "--port") or "8000")
        self.api_key = _first(flags, "--api-key") or os.environ.get(KEY_ENV.get(engine, ""), "")
        self.context = int(_first(flags, "--max-model-len", "--context-length", "--ctx-size") or "0")
        self.parallel = int(_first(flags, "--parallel") or "1")
        self.tools = "--tool-call-parser" in flags
        self.fault = _first(flags, "--stub-fault") or ""
        self.load_s = float(_first(flags, "--stub-load-s") or "6")
        self.start_s = float(_first(flags, "--stub-start-s") or "4")
        self.flags = flags


def _first(flags: dict[str, list[str]], *names: str) -> str | None:
    for name in names:
        values = flags.get(name)
        if values:
            return values[0]
    return None


# --------------------------------------------------------------------------
# The model on disk
# --------------------------------------------------------------------------


class Model:
    """What the launch's weights look like from inside the container."""

    def __init__(self, path: str, architecture: str, shards: int) -> None:
        self.path = path
        self.architecture = architecture
        self.shards = shards


def find_model(model: str, hf_home: str) -> Model | str:
    """The model as the container sees it, or a sentence saying why not.

    A path (llama.cpp's ``-m``) must be a GGUF file; a hub id must have a
    snapshot under ``<HF_HOME>/hub`` holding a ``config.json`` -- what a real
    engine with ``HF_HUB_OFFLINE=1`` needs too."""
    if model.startswith("/"):
        try:
            with open(model, "rb") as fh:
                magic = fh.read(4)
        except OSError as exc:
            return f"{model}: {exc.strerror or exc}"
        if magic != b"GGUF":
            return f"{model} is not a GGUF file (magic {magic!r})"
        return Model(model, "gguf", 1)
    repo_dir = os.path.join(hf_home, "hub", "models--" + model.replace("/", "--"))
    snapshots = sorted(glob.glob(os.path.join(repo_dir, "snapshots", "*")))
    ref = os.path.join(repo_dir, "refs", "main")
    if os.path.isfile(ref):
        with open(ref) as fh:
            pinned = os.path.join(repo_dir, "snapshots", fh.read().strip())
        snapshots = [pinned] if os.path.isdir(pinned) else snapshots
    for snap in snapshots:
        config = os.path.join(snap, "config.json")
        if not os.path.isfile(config):
            continue
        try:
            with open(config) as fh:
                archs = json.load(fh).get("architectures") or ["unknown"]
        except (OSError, ValueError) as exc:
            return f"{config}: unreadable ({exc})"
        shards = len(glob.glob(os.path.join(snap, "*.safetensors")))
        return Model(snap, str(archs[0]), max(shards, 1))
    return f"{model} is not in {hf_home}/hub (HF_HUB_OFFLINE=1, nothing to load)"


# --------------------------------------------------------------------------
# What it prints while it "loads"
# --------------------------------------------------------------------------


def _bar(label: str, done: int, total: int) -> str:
    pct = int(100 * done / total)
    return f"{label}: {pct:3d}% Completed | {done}/{total} [00:00<00:00]"


def startup_steps(launch: Launch, model: Model) -> list[tuple[str, float]]:
    """``(line, seconds to wait after it)`` for a healthy start, ending at the
    point where the real engine binds its port. Each engine's markers are its
    own words, as MARKERS records them; tests/unit/test_Drate_infrince_stub.py
    reads these through ``progress.from_runtime_log`` so the two cannot drift."""
    e, n = launch.engine, model.shards
    # Every count from 0/n to n/n is held for a while, the last one too: a
    # fraction the 1-2 s pollers never see is a progress bar never drawn.
    per_step = launch.load_s / (n + 1)
    shards = [(_bar("Loading safetensors checkpoint shards", i, n), per_step) for i in range(n + 1)]
    head = [(f"derate stub engine: impersonating {e} for {launch.model}; no inference is performed", 0.0)]
    if e == "vllm":
        steps = [
            (f"(APIServer pid=1) INFO [model.py:691] Resolved architecture: {model.architecture}", 0.0),
            (f"(APIServer pid=1) INFO [model.py:2031] Using max model len {launch.context}", 0.0),
            (f"(EngineCore pid=107) INFO [gpu_model_runner.py:2000] Starting to load model {model.path}...", 0.5),
        ]
        steps += shards
        steps += [
            (f"(EngineCore pid=107) INFO [default_loader.py:430] Loading weights took {launch.load_s:.2f} seconds", launch.start_s / 2),
            ("(EngineCore pid=107) INFO [core.py:372] init engine (profile, create kv cache, warmup model) took 0.01 s", launch.start_s / 2),
            (f"(APIServer pid=1) INFO [entry.py:139] Starting vLLM server on http://{launch.host}:{launch.port}", 0.0),
        ]
    elif e == "sglang":
        steps = [(f"[2026-12-04 00:00:00] Load weight begin. avail mem=100.00 GB ({model.architecture})", 0.5)]
        steps += shards
        steps += [
            ("[2026-12-04 00:00:00] Load weight end. type=stub, dtype=torch.bfloat16, mem usage=0.00 GB.", launch.start_s / 2),
            ("[2026-12-04 00:00:00] Capture cuda graph begin. This can take up to several minutes.", launch.start_s / 2),
        ]
    elif e == "llamacpp":
        slot = launch.context // max(launch.parallel, 1)
        steps = [
            (f"0.00.006.387 I srv    load_model: loading model '{model.path}'", launch.load_s),
            (f"0.00.642.817 I srv    load_model: initializing, n_slots = {launch.parallel}, n_ctx_slot = {slot}, kv_unified = 'false'", launch.start_s),
            ("0.00.644.964 I srv  server_run_i: model loaded", 0.0),
        ]
    else:  # tts
        steps = [(f"INFO derate.tts default voices: {len(VOICES)} stub voice(s)", 0.5)]
        steps += [(f"Loading weights: {int(100 * i / n):3d}%| {i}/{n} [00:00<00:00]", per_step) for i in range(n + 1)]
        steps += [
            # The starting marker first, then the wait: a start the poll
            # cannot see is a phase the UI never draws.
            (f"INFO derate.tts loaded {launch.model} on cuda in {launch.load_s:.1f}s: {SAMPLE_RATE} Hz, 2048 positions, {len(VOICES)} voice(s)", launch.start_s),
        ]
    return head + steps


def ready_lines(launch: Launch) -> list[str]:
    """What the engine prints once the port is bound."""
    url = f"http://{launch.host}:{launch.port}"
    if launch.engine == "llamacpp":
        return [f"0.00.645.019 I srv  server_on_li: listening on {url}"]
    if launch.engine == "sglang":
        return [f"INFO:     Uvicorn running on {url} (Press CTRL+C to quit)",
                "[2026-12-04 00:00:00] The server is fired up and ready to roll!"]
    return ["INFO:     Application startup complete.", f"INFO:     Uvicorn running on {url} (Press CTRL+C to quit)"]


def fatal_steps(launch: Launch, reason: str) -> list[str]:
    return [f"derate stub engine ({launch.engine}): {reason}", FATAL_LINE[launch.engine]]


# --------------------------------------------------------------------------
# Answers
# --------------------------------------------------------------------------


class Counters:
    """The engine's own counters, for /metrics. Monotonic, one lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.prompt = 0
        self.generation = 0
        self.requests = 0
        self.running = 0
        self.decode_s = 0.0


def _words(text: str) -> list[str]:
    return text.split()


def _text_of(content: object) -> tuple[str, int, int]:
    """``(text, images, audio clips)`` of one message's content."""
    if isinstance(content, str):
        return content, 0, 0
    texts, images, audio = [], 0, 0
    for part in content if isinstance(content, list) else []:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind == "text":
            texts.append(str(part.get("text", "")))
        elif kind in ("image_url", "input_image"):
            images += 1
        elif kind in ("input_audio", "audio_url"):
            audio += 1
    return " ".join(texts), images, audio


def reply_for(launch: Launch, model: Model, body: dict) -> tuple[list[str], int, str]:
    """``(completion words, prompt tokens, finish_reason)`` for a chat or a
    completion body. The words name the engine, the served model and its
    architecture, and echo the last thing the caller said."""
    if "messages" in body:
        prompt_words, said, images, audio = 0, "", 0, 0
        for message in body.get("messages") or []:
            text, i, a = _text_of(message.get("content") if isinstance(message, dict) else "")
            prompt_words += len(_words(text))
            images += i
            audio += a
            if isinstance(message, dict) and message.get("role") == "user":
                said = text
    else:
        prompt = body.get("prompt", "")
        said = prompt if isinstance(prompt, str) else " ".join(map(str, prompt))
        prompt_words, images, audio = len(_words(said)), 0, 0
    extra = (f" · {images} image(s)" if images else "") + (f" · {audio} audio clip(s)" if audio else "")
    words = _words(f"stub {launch.engine} · {launch.served} · {model.architecture}{extra} · heard: {said[:200]}")
    limit = body.get("max_tokens") or body.get("max_completion_tokens")
    finish = "stop"
    if isinstance(limit, int) and 0 < limit < len(words):
        words, finish = words[:limit], "length"
    return words, max(prompt_words, 1) + 4 * images, finish


def embedding_of(text: str, dims: int = 384) -> list[float]:
    """A deterministic unit vector: the same text, the same vector."""
    raw = b""
    counter = 0
    while len(raw) < dims * 4:
        raw += hashlib.sha256(f"{counter}:{text}".encode()).digest()
        counter += 1
    values = [(b - 127.5) / 127.5 for b in raw[:dims]]
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [round(v / norm, 6) for v in values]


def wav_tone(seconds: float = 0.5, hz: float = 440.0) -> bytes:
    frames = int(SAMPLE_RATE * seconds)
    samples = struct.pack(
        f"<{frames}h", *(int(8000 * math.sin(2 * math.pi * hz * i / SAMPLE_RATE)) for i in range(frames))
    )
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(samples)
    return out.getvalue()


def multipart_file(content_type: str, body: bytes) -> tuple[bytes | None, dict[str, str]]:
    """``(the uploaded file's bytes, the other form fields)``."""
    message = email.parser.BytesParser(policy=email.policy.default).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
    )
    data, fields = None, {}
    for part in message.iter_parts() if message.is_multipart() else []:
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True) or b""
        if part.get_filename() is not None:
            data = payload
        elif name:
            fields[str(name)] = payload.decode("utf-8", "replace")
    return data, fields


def metrics_text(launch: Launch, counters: Counters) -> str:
    with counters.lock:
        prompt, gen, reqs, running, decode = (counters.prompt, counters.generation, counters.requests,
                                              counters.running, counters.decode_s)
    prefix = {"vllm": "vllm:", "sglang": "sglang:", "llamacpp": "llamacpp:"}[launch.engine]
    label = f'{{model_name="{launch.served}"}}'
    rows = [
        (f"{prefix}prompt_tokens_total", prompt),
        (f"{prefix}generation_tokens_total", gen),
        (f"{prefix}num_requests_running", running),
        (f"{prefix}num_requests_waiting", 0),
        (f"{prefix}kv_cache_usage_perc", 0.0),
        (f"{prefix}num_preemptions_total", 0),
        (f"{prefix}request_success_total", reqs),
        (f"{prefix}request_decode_time_seconds_sum", round(decode, 6)),
        (f"{prefix}request_decode_time_seconds_count", reqs),
        (f"{prefix}prefix_cache_queries_total", prompt),
        (f"{prefix}prefix_cache_hits_total", 0),
    ]
    lines = ["# HELP derate_stub this engine is a stub; no inference is performed"]
    lines += [f"{name}{label} {value}" for name, value in rows]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "derate-stub/1"
    launch: Launch
    model: Model
    counters: Counters

    def log_message(self, fmt: str, *args: object) -> None:  # one access line, uvicorn's shape
        sys.stdout.write(f'INFO:     {self.client_address[0]}:{self.client_address[1]} - "{self.requestline}" {args[1] if len(args) > 1 else ""}\n')
        sys.stdout.flush()

    # -- plumbing ----------------------------------------------------------

    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: object) -> None:
        self._send(status, json.dumps(payload).encode())

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": {"message": message, "type": "invalid_request_error", "code": status}})

    def _body(self) -> bytes:
        length = int(self.headers.get("content-length") or 0)
        return self.rfile.read(length) if length else b""

    def _authorised(self) -> bool:
        key = self.launch.api_key
        if not key or not self.path.startswith("/v1"):
            return True
        return self.headers.get("authorization", "") == f"Bearer {key}"

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    # -- routes ------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        path = self.path.split("?", 1)[0]
        if path == "/health":
            return self._send(200, b"", "text/plain")
        if path == "/metrics" and self.launch.engine != "tts":
            return self._send(200, metrics_text(self.launch, self.counters).encode(), "text/plain; version=0.0.4")
        if not self._authorised():
            return self._error(401, "Unauthorized")
        if path == "/v1/models":
            row = {"id": self.launch.served, "object": "model", "owned_by": "derate-stub",
                   "root": self.launch.model, "max_model_len": self.launch.context}
            payload: dict = {"object": "list", "data": [row]}
            if self.launch.engine == "llamacpp":
                payload["models"] = [{"name": self.launch.served, "model": self.launch.served}]
            return self._json(200, payload)
        if path == "/v1/audio/voices" and self.launch.engine == "tts":
            return self._json(200, {"object": "list", "data": [{"id": v} for v in VOICES], "skipped": []})
        return self._error(404, f"stub {self.launch.engine}: no route GET {path}")

    def do_POST(self) -> None:  # noqa: N802
        raw = self._body()
        try:
            self._post(self.path.split("?", 1)[0], raw)
        except Exception as exc:  # a stub bug is a 500 with its reason, never a dropped socket
            self._error(500, f"stub {self.launch.engine}: {type(exc).__name__}: {exc}")

    def _post(self, path: str, raw: bytes) -> None:
        if not self._authorised():
            return self._error(401, "Unauthorized")
        if path == "/v1/audio/transcriptions" and self.launch.engine != "tts":
            return self._transcribe(raw)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return self._error(400, "body is not JSON")
        if not isinstance(body, dict):
            return self._error(400, "body is not a JSON object")
        if body.get("model") not in (None, self.launch.served):
            return self._error(404, f"The model `{body.get('model')}` does not exist.")
        if self.launch.engine == "tts":
            if path == "/v1/audio/speech":
                return self._speech(body)
            return self._error(404, f"stub tts: no route POST {path}")
        if path in ("/v1/chat/completions", "/v1/completions"):
            return self._complete(body, chat=path.endswith("chat/completions"))
        if path == "/v1/embeddings":
            return self._embed(body)
        return self._error(404, f"stub {self.launch.engine}: no route POST {path}")

    # -- endpoints -----------------------------------------------------------

    def _complete(self, body: dict, *, chat: bool) -> None:
        started = time.monotonic()
        words, prompt_tokens, finish = reply_for(self.launch, self.model, body)
        tool_calls = None
        if chat and self.launch.tools and body.get("tools"):
            fn = (body["tools"][0] or {}).get("function", {})
            tool_calls = [{"id": "call_stub_0", "type": "function",
                           "function": {"name": fn.get("name", "unknown"), "arguments": "{}"}}]
            words, finish = [], "tool_calls"
        usage = {"prompt_tokens": prompt_tokens, "completion_tokens": len(words),
                 "total_tokens": prompt_tokens + len(words)}
        with self.counters.lock:
            self.counters.running += 1
        try:
            if body.get("stream"):
                self._stream(words, usage, finish, chat=chat, tool_calls=tool_calls,
                             include_usage=bool((body.get("stream_options") or {}).get("include_usage")))
            else:
                text = " ".join(words)
                choice = ({"index": 0, "message": {"role": "assistant", "content": text or None,
                                                   **({"tool_calls": tool_calls} if tool_calls else {})},
                           "finish_reason": finish} if chat
                          else {"index": 0, "text": text, "finish_reason": finish})
                self._json(200, {"id": "cmpl-stub", "object": "chat.completion" if chat else "text_completion",
                                 "created": int(time.time()), "model": self.launch.served,
                                 "system_fingerprint": f"derate-stub-{self.launch.engine}",
                                 "choices": [choice], "usage": usage})
        finally:
            with self.counters.lock:
                self.counters.running -= 1
                self.counters.requests += 1
                self.counters.prompt += prompt_tokens
                self.counters.generation += len(words)
                self.counters.decode_s += time.monotonic() - started

    def _stream(self, words: list[str], usage: dict, finish: str, *, chat: bool,
                tool_calls: list | None, include_usage: bool) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        kind = "chat.completion.chunk" if chat else "text_completion"

        def frame(choices: list, **extra: object) -> None:
            payload = {"id": "cmpl-stub", "object": kind, "created": int(time.time()),
                       "model": self.launch.served, "choices": choices, **extra}
            self._chunk(b"data: " + json.dumps(payload).encode() + b"\n\n")

        if chat:
            frame([{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}])
        if tool_calls:
            frame([{"index": 0, "delta": {"tool_calls": [{"index": 0, **tool_calls[0]}]}, "finish_reason": None}])
        for i, word in enumerate(words):
            piece = word if i == 0 else " " + word
            frame([{"index": 0, "delta": {"content": piece}, "finish_reason": None} if chat
                   else {"index": 0, "text": piece, "finish_reason": None}])
            time.sleep(0.02)
        frame([{"index": 0, "delta": {}, "finish_reason": finish} if chat
               else {"index": 0, "text": "", "finish_reason": finish}])
        if include_usage:
            frame([], usage=usage)
        self._chunk(b"data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def _embed(self, body: dict) -> None:
        inputs = body.get("input", "")
        items = inputs if isinstance(inputs, list) else [inputs]
        data = [{"object": "embedding", "index": i, "embedding": embedding_of(str(text))}
                for i, text in enumerate(items)]
        tokens = sum(max(len(_words(str(t))), 1) for t in items)
        with self.counters.lock:
            self.counters.requests += 1
            self.counters.prompt += tokens
        self._json(200, {"object": "list", "data": data, "model": self.launch.served,
                         "usage": {"prompt_tokens": tokens, "total_tokens": tokens}})

    def _transcribe(self, raw: bytes) -> None:
        data, fields = multipart_file(self.headers.get("content-type", ""), raw)
        if data is None:
            return self._error(400, "no file in the multipart body")
        if fields.get("model") not in (None, self.launch.served):
            return self._error(404, f"The model `{fields.get('model')}` does not exist.")
        text = (f"stub {self.launch.engine} · {self.launch.served} · {self.model.architecture} · "
                f"heard {len(data)} bytes of audio")
        with self.counters.lock:
            self.counters.requests += 1
        if fields.get("response_format") == "text":
            return self._send(200, text.encode(), "text/plain; charset=utf-8")
        self._json(200, {"text": text})

    def _speech(self, body: dict) -> None:
        text = body.get("input")
        if not isinstance(text, str) or not text.strip():
            return self._error(400, "`input` must be a non-empty string")
        voice = body.get("voice") or VOICES[0]
        if voice not in VOICES:
            return self._error(400, f"voice {voice!r} is not one of {', '.join(VOICES)}")
        audio = wav_tone(seconds=min(0.2 + 0.05 * len(_words(text)), 3.0))
        with self.counters.lock:
            self.counters.requests += 1
        self.send_response(200)
        self.send_header("content-type", "audio/wav")
        self.send_header("content-length", str(len(audio)))
        self.send_header("x-sample-rate", str(SAMPLE_RATE))
        self.end_headers()
        self.wfile.write(audio)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


def say(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def version_line(engine: str) -> str | None:
    """llama.cpp's ``--version`` answer, which the pin check reads."""
    return "version: 0 (derate-stub)" if engine == "llamacpp" else None


def main(engine: str, args: list[str]) -> int:
    if "--version" in args and version_line(engine):
        say(version_line(engine) or "")
        return 0
    # PID 1 ignores SIGTERM unless it installs a handler; `docker stop` must
    # stop this the way it stops the real engine, not after its timeout.
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    launch = Launch(engine, args)
    found = find_model(launch.model, os.environ.get("HF_HOME", "/cache/huggingface"))
    if isinstance(found, str):
        for line in fatal_steps(launch, found):
            say(line)
        return 1
    steps = startup_steps(launch, found)
    if launch.fault == "fatal":
        # Up to and including the first loading line, then the death: the
        # launch must be seen to start loading before it fails.
        first_load = next((i for i, (line, _) in enumerate(steps) if "load" in line.lower()), 0)
        for line, _ in steps[: first_load + 1]:
            say(line)
        time.sleep(launch.load_s / 2)  # long enough for a 1-2 s poller to see it load
        for line in fatal_steps(launch, "--stub-fault=fatal asked for a death at load"):
            say(line)
        return 1
    for line, pause in steps:
        say(line)
        time.sleep(pause)
    Handler.launch, Handler.model, Handler.counters = launch, found, Counters()
    server = ThreadingHTTPServer((launch.host, launch.port), Handler)
    server.daemon_threads = True
    for line in ready_lines(launch):
        say(line)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
