"""L14: what each engine's `functions.py` says works, seen to work.

A flag in the command proves nothing: ds4 was sent `--mtp` and never drafted,
because it was also told to serve several users. So each check here looks at
the answer -- the colour named, the schema met, the tokens reused -- through
the coordinator, the way an agent asks.

`--live --record --origin <a test coordinator>` writes what was seen to `engines/<name>/proofs.json`, with
the image it was seen on, and `test_engine_requirements.py` fails for a
function that works with no such line, or with one from another image.
"""

from __future__ import annotations

import base64
import datetime
import json
import re
import struct
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from backend.models.bench import metrics_scrape
from backend.models.Drate_infrince.engines import ENGINES, functions
from backend.models.Drate_infrince.images import image_for
from tests import spec_sweep
from tests.Drate_infrince_data import live_cases
from tests.Drate_infrince_data.access import docker, raw
from tests.Drate_infrince_data.cases import FAIL, PASS, Cell
from tests.ds4_models import PROMPTS, built_from

ENGINES_DIR = Path(functions.__file__).parent
LONG = " ".join(f"item{i}" for i in range(900)) + "\nHow many lists is that? Answer in one word."


class Unmet(Exception):
    """The function did not do what its entry says."""


@dataclass(frozen=True)
class Run:
    """One launch, and what to check on it."""

    model: str
    checks: tuple[str, ...]
    over: dict = field(default_factory=dict)


_CHAT = ("chat", "streaming", "usage", "tools", "thinking", "stop", "json_schema", "concurrency", "prompt_reuse",
         "key", "too_long")
_QWEN3 = "Qwen/Qwen3-0.6B"
_PARSERS = {"engine_options": {"tool_call_parser": "hermes", "reasoning_parser": "qwen3"}}
_V4 = "hf://antirez/deepseek-v4-gguf/DeepSeek-V4-Flash-IQ2XXS-w2Q2K-AProjQ8-SExpQ8-OutQ8-chat-v2-imatrix-0731.gguf"
_V41 = "hf://antirez/deepseek-v4.1-flash-gguf/DeepSeek-V4.1-Flash-1214-IQ2_XXS-Q2_K-imatrix.gguf"
_GLM = "hf://antirez/glm-5.3-flash-gguf/GLM-5.3-Flash-Q2.gguf"
_QWEN38 = "hf://antirez/qwen3.8-flash-next-gguf/Qwen3.8-Flash-Next-Q2.gguf"
_ALL = ("drafting", "images", "saved_chats")


def _ds4(**chosen: str) -> dict:
    return {"engine_options": {"functions": {"drafting": "off", **chosen}}}


RUNS: dict[str, tuple[Run, ...]] = {
    "vllm": (
        Run(_QWEN3, _CHAT, {"concurrency": 2, "context": 8192, **_PARSERS}),
        Run(_QWEN3, ("drafting",), {"context": 8192, "speculative": {"method": "ngram", "num_speculative_tokens": 3}}),
        Run("Qwen/Qwen3-VL-2B-Instruct", ("images",), {"context": 8192}),
    ),
    "sglang": (
        Run(_QWEN3, _CHAT, {"concurrency": 2, "context": 8192,
                            "engine_options": {"tool_call_parser": "hermes", "reasoning_parser": "qwen3"}}),
    ),
    "llamacpp": (Run("hf://unsloth/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_K_M.gguf", _CHAT, {"concurrency": 2, "context": 8192}),),
    "tts": (Run("Audio8/Audio8-TTS-Preview-0.6b", ("speech", "key", "concurrency", "too_long"), {"concurrency": 2}),),
    "ds4": (
        Run(_V4, tuple(c for c in _CHAT if c not in ("json_schema", "concurrency")), {"context": 8192, **_ds4()}),
        # These and GLM leave a Spark that also runs a desktop a few GiB, under what the gate keeps free.
        Run(_V4, ("concurrency",), {"context": 8192, "concurrency": 2, "allow_over_live_memory": True}),
        Run(_V4, ("exact_math", "power", "answer_length"),
            {"context": 8192, "allow_over_live_memory": True,
             **_ds4(exact_math="on", power="40", answer_length="1024")}),
        Run(_V41, ("expert_cache",), {"context": 8192, **_ds4(expert_cache="80")}),
        # It drafts, and keeps 844 of 929 guessed tokens by ds4's log, but is no
        # faster for it (models.json): there is no speed-up here to check.
        Run(_V41, ("saved_chats",), {"context": 8192, **_ds4(drafting="on", saved_chats="4")}),
        Run(_GLM, _ALL, {"context": 8192, "allow_over_live_memory": True,
                         **_ds4(drafting="on", images="on", saved_chats="4")}),
        # The one with room to spare, so last: what it proves is what is kept.
        Run(_QWEN38, _ALL, {"context": 8192, **_ds4(drafting="on", images="on", saved_chats="4")}),
        Run(_QWEN38, ("exact_sampling",), {"context": 8192, **_ds4(drafting="on", exact_sampling="on")}),
    ),
}


@dataclass
class Asked:
    """One launched deployment, and how to talk to it: through the coordinator
    at *base*, or the engine's own port where there is none (`direct_cases`)."""

    live: object
    dep_id: str
    served: str
    backend: str
    base: str

    @property
    def auth(self) -> dict:
        return {"Authorization": f"Bearer {self.live.api_key}"}

    def post(self, body: dict, path: str = "/v1/chat/completions", headers: dict | None = None):
        status, _, text = raw(self.base + path, timeout=900, body=json.dumps({"model": self.served, **body}).encode(),
                              headers={**(self.auth if headers is None else headers), "content-type": "application/json"})
        return status, text

    def ask(self, content, **more) -> dict:
        """One answered chat; `Unmet` when it was refused."""
        body = {"messages": content if isinstance(content, list) and content and "role" in content[0]
                else [{"role": "user", "content": content}], "max_tokens": 1200, "temperature": 0, **more}
        status, text = self.post(body)
        if status != 200:
            raise Unmet(f"answered {status}: {text[:200]!r}")
        answer = json.loads(text)
        answer["said"] = (answer["choices"][0]["message"].get("content") or "").strip()
        return answer

    def argv(self) -> list[str]:
        name = self.live.container_of(self.dep_id)[0]
        return json.loads(docker("inspect", "--format", "{{json .Config.Cmd}}", name)[1])


def image_version(image: str) -> str:
    """What was inside *image*: a tag moves, and this does not."""
    return docker("image", "inspect", "--format", "{{.Id}}", image)[1].removeprefix("sha256:")[:12]


def _thought(answer: dict) -> str:
    message = answer["choices"][0]["message"]
    return message.get("reasoning_content") or message.get("reasoning") or ""


def _cached(answer: dict) -> int:
    return (answer["usage"].get("prompt_tokens_details") or {}).get("cached_tokens") or 0


def chat(a: Asked) -> str:
    said = a.ask("What is the capital of France? Answer in one word.")["said"]
    if "paris" not in said.lower():
        raise Unmet(f"asked for the capital of France, it said {said[:80]!r}")
    return "named the capital of France"


def _stream(a: Asked, **more) -> tuple[int, dict]:
    status, text = a.post({"messages": [{"role": "user", "content": "Count from 1 to 20."}], "max_tokens": 200,
                           "stream": True, "stream_options": {"include_usage": True}, **more})
    events = [line[5:].strip() for line in text.decode().splitlines() if line.startswith("data:")]
    if status != 200 or not events or events[-1] != "[DONE]":
        raise Unmet(f"answered {status} with {len(events)} events, the last {events[-1:]}")
    parsed = [json.loads(e) for e in events[:-1]]
    return len(parsed), next((e["usage"] for e in reversed(parsed) if e.get("usage")), {})


def streaming(a: Asked) -> str:
    count, _ = _stream(a)
    if count < 5:
        raise Unmet(f"the reply came in {count} pieces")
    return f"a reply in {count} pieces"


def usage(a: Asked) -> str:
    _, streamed = _stream(a)
    plain = a.ask("Say hello.")["usage"]
    if min(u.get(k) or 0 for u in (streamed, plain) for k in ("prompt_tokens", "completion_tokens")) <= 0:
        raise Unmet(f"streamed {streamed}, plain {plain}")
    return "counted both ways, streamed and not"


def tools(a: Asked) -> str:
    first = [{"role": "user", "content": "What is the weather in Paris? Use the tool."}]
    call = a.ask(first, tools=live_cases.TOOLS)["choices"][0]["message"]
    calls = call.get("tool_calls") or []
    if not calls or "paris" not in calls[0]["function"]["arguments"].lower():
        raise Unmet(f"no call for Paris: {str(call)[:200]}")
    done = a.ask([*first, {"role": "assistant", "content": call.get("content") or "", "tool_calls": calls},
                  {"role": "tool", "tool_call_id": calls[0]["id"], "content": "31 degrees and sunny"}], tools=live_cases.TOOLS)
    if "31" not in done["said"]:
        raise Unmet(f"it did not use the tool's answer: {done['said'][:120]!r}")
    return "called the tool and used its answer"


def thinking(a: Asked) -> str:
    text = "Is 91 a prime number? Answer yes or no."
    if not _thought(a.ask(text)):
        raise Unmet("it did not think when left to itself")
    if thought := _thought(a.ask(text, **_unthinking(a))):
        raise Unmet(f"it thought after being told not to: {thought[:80]!r}")
    return "thought, and stopped when told to"


def _unthinking(a: Asked) -> dict:
    """How this engine is told not to think."""
    return {"think": False} if a.live.engine == "ds4" else {"chat_template_kwargs": {"enable_thinking": False}}


def stop(a: Asked) -> str:
    answer = a.ask("Write the numbers 1 to 10 separated by spaces, nothing else.", stop=["5"], **_unthinking(a))
    if "5" in answer["said"] or "4" not in answer["said"] or answer["choices"][0]["finish_reason"] != "stop":
        raise Unmet(f"told to stop at 5, it said {answer['said'][:80]!r}")
    return "stopped before the word it was given"


def json_schema(a: Asked) -> str:
    schema = {"type": "object", "additionalProperties": False, "required": ["full_name", "years"],
              "properties": {"full_name": {"type": "string"}, "years": {"type": "integer"}}}
    said = a.ask("Ada Lovelace was 36. Give her name and age as JSON with the keys name and age.",
                 response_format={"type": "json_schema", "json_schema": {"name": "person", "schema": schema, "strict": True}})["said"]
    try:
        got = json.loads(said)
    except ValueError:
        raise Unmet(f"not JSON: {said[:120]!r}") from None
    if set(got) != {"full_name", "years"} or type(got["years"]) is not int:
        raise Unmet(f"it ignored the schema: {said[:120]!r}")
    return "kept to a schema the message contradicted"


def _red_square() -> str:
    """A 224 x 224 red PNG, as a data URI."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    pixels = (b"\0" + b"\xe6\x10\x10" * 224) * 224
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 224, 224, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def images(a: Asked) -> str:
    said = a.ask([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": _red_square()}},
        {"type": "text", "text": "What colour is this picture? Answer in one word."}]}])["said"]
    if "red" not in said.lower():
        raise Unmet(f"shown a red square, it said {said[:80]!r}")
    return "named the colour of a red square"


def _rate(a: Asked, kind: str) -> float:
    """Tokens a second, answering one of the prompts the rows were timed with."""
    started, answer = time.monotonic(), a.ask(PROMPTS[kind], max_tokens=600)
    return answer["usage"]["completion_tokens"] / (time.monotonic() - started)


def drafting(a: Asked) -> str:
    if a.live.engine == "ds4":
        # ds4 reports no count of drafted tokens, so it is told by its speed
        # (`ds4_models --function drafting`) and by the mode it started in.
        argv = a.argv()
        if "--batched-session" in argv:
            raise Unmet("started for several users, where ds4 never drafts")
        model = ENGINES["ds4"].proved_model(a.live.model_id.removeprefix("hf://"))
        kind, off, _ = max(model.function("drafting").speeds, key=lambda s: s[2] / s[1])
        if (rate := _rate(a, kind)) <= off:
            raise Unmet(f"{rate:.1f} tok/s with drafting, {off} without")
        return f"{rate:.0f} tok/s on {kind}, {off:g} without it"
    a.ask("Repeat this list five times: " + " ".join(f"word{i}" for i in range(30)), max_tokens=600)
    _, _, text = raw(a.backend + a.live.spec.metrics_path, headers=a.auth, timeout=30)
    if not (took := metrics_scrape.spec_decode(text.decode()).accepted_tokens):
        raise Unmet("no drafted word was accepted")
    return f"{took:.0f} drafted tokens accepted"


def exact_sampling(a: Asked) -> str:
    if "--mtp-exact-sampling" not in a.argv() or not {"--mtp", "--dspark"} & set(a.argv()):
        raise Unmet("drafting with normal randomness was not what started")
    said = {a.ask("Name one animal. Answer in one word.", temperature=1.0, think=False)["said"] for _ in range(6)}
    if not all(said):
        raise Unmet("an empty answer")
    return f"answered while drafting, {len(said)} different answers of 6"


def concurrency(a: Asked) -> str:
    out: dict[int, object] = {}

    def one(i: int) -> None:
        started = time.monotonic()
        if a.live.engine == "tts":
            out[i] = (_speak(a, f"This is sentence number {i}.")[0] == 200, started, time.monotonic())
            return
        a.post({"messages": [{"role": "user", "content": f"Write 120 words about the number {i}."}],
                "max_tokens": 160, "temperature": 0})
        out[i] = (True, started, time.monotonic())

    one(9)
    alone = out[9][2] - out[9][1]
    threads = [threading.Thread(target=one, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if not all(out[i][0] for i in (1, 2)):
        raise Unmet("one of two requests at once was refused")
    if a.live.engine == "tts":
        return "two requests at once both answered"
    # One after another would end about a whole answer apart.
    if abs(out[1][2] - out[2][2]) > 0.6 * alone:
        raise Unmet("the second answer waited for the first")
    return "two answers written side by side"


def prompt_reuse(a: Asked) -> str:
    first = [{"role": "user", "content": LONG}]
    # Cut off while it thinks, it has said nothing to send back, and a made-up
    # reply is another chat.
    answer = a.ask(first, max_tokens=3000)
    if not answer["said"]:
        raise Unmet("it never finished its first answer")
    again = a.ask([*first, {"role": "assistant", "content": answer["said"]}, {"role": "user", "content": "Are you sure?"}],
                  max_tokens=300)
    reused = _cached(again)
    if a.live.engine == "sglang":  # it keeps the count to its own log
        counts = re.findall(r"#cached-token: (\d+)", docker("logs", a.live.container_of(a.dep_id)[0])[1])
        reused = int(counts[-1]) if counts else 0
    if reused < 1000:
        raise Unmet(f"{reused} of {again['usage']['prompt_tokens']} tokens reused")
    return f"{reused} of {again['usage']['prompt_tokens']} tokens reused by a follow-up"


def saved_chats(a: Asked) -> str:
    one, other = ([{"role": "user", "content": f"{who} {LONG}"}] for who in ("Ann:", "Bob:"))
    for chat_ in (one, other):
        a.ask(chat_, max_tokens=64)
    back = a.ask(one, max_tokens=64)
    if _cached(back) < 1000:
        raise Unmet(f"{_cached(back)} tokens reused after another chat")
    return f"{_cached(back)} of {back['usage']['prompt_tokens']} tokens reused after another chat"


def key(a: Asked) -> str:
    path = "/v1/models"
    bad = [raw(a.backend + path, headers=h, timeout=30)[0] for h in ({}, {"Authorization": "Bearer wrong"})]
    if bad != [401, 401]:
        raise Unmet(f"without a key and with a wrong one it answered {bad}")
    return "401 without a key and with a wrong one"


def too_long(a: Asked) -> str:
    if a.live.engine == "tts":
        status, body = _speak(a, "word " * 40_000)
    else:
        status, body = a.post({"messages": [{"role": "user", "content": "word " * 40_000}], "max_tokens": 8})
    if not 400 <= status < 500:
        raise Unmet(f"a prompt far past the window answered {status}: {body[:120]!r}")
    return f"a prompt far past the window answered {status}"


def _speak(a: Asked, text: str) -> tuple[int, bytes]:
    _, _, voices = raw(f"{a.base}/v1/audio/voices?model={a.served}", headers=a.auth, timeout=30)
    return a.post({"input": text, "voice": json.loads(voices)["data"][0]["id"]}, "/v1/audio/speech")


def speech(a: Asked) -> str:
    status, audio = _speak(a, "Hello from derate.")
    if status != 200 or len(audio) <= 1024:
        raise Unmet(f"answered {status} with {len(audio)} bytes")
    return f"{len(audio) // 1024} KiB of sound"


def expert_cache(a: Asked) -> str:
    argv = a.argv()
    if argv.count("--ssd-streaming-cache-experts") != 1 or "80GB" not in argv:
        raise Unmet(f"it was told {argv}")
    chat(a)
    return "answered with an 80 GB cache"


def exact_math(a: Asked) -> str:
    if "--quality" not in a.argv() or "paris" not in a.ask("The capital of France, in one word?")["said"].lower():
        raise Unmet("it was not told to, or answered wrongly")
    return "answered with it on"


def power(a: Asked) -> str:
    argv = a.argv()
    if argv[argv.index("--power") + 1] != "40":
        raise Unmet("it was not told to")
    kind, off, _ = ENGINES["ds4"].proved_model(a.live.model_id.removeprefix("hf://")).function("power").speeds[0]
    if (rate := _rate(a, kind)) >= 0.9 * off:
        raise Unmet(f"{rate:.1f} tok/s at 40%, {off} at 100%")
    return f"{rate:.1f} tok/s on {kind} at 40%, {off:g} at 100%"


def answer_length(a: Asked) -> str:
    status, text = a.post({"messages": [{"role": "user", "content": "Count from 1 to 5000, one number per line."}],
                           "temperature": 0, "think": False})
    made = json.loads(text)["usage"]["completion_tokens"] if status == 200 else 0
    if not 1000 <= made <= 1024:
        raise Unmet(f"told 1024 at the most, it wrote {made}")
    return f"an answer with no limit of its own ended at {made} tokens"


CHECKS: dict[str, Callable[[Asked], str]] = {f.__name__: f for f in (
    chat, streaming, usage, tools, thinking, stop, json_schema, images, drafting, exact_sampling, concurrency,
    prompt_reuse, saved_chats, key, too_long, speech, expert_cache, exact_math, power, answer_length)}


def proofs(name: str) -> dict:
    path = ENGINES_DIR / name / "proofs.json"
    return json.loads(path.read_text()) if path.exists() else {}


def record(live, model: str, seen: dict[str, str]) -> None:
    """Write *seen* beside the engine. Another image or version starts the
    list again: what an older one did says nothing about this one."""
    spec = live.spec
    if (image := image_for(spec, live.arch)) != spec.default_image:
        live.say(f"not recorded: this machine runs {image}, and the proofs are of {spec.default_image}")
        return
    version = image_version(image)
    old = proofs(spec.name)
    same = (old.get("image"), old.get("version")) == (image, version)
    today = datetime.date.today().isoformat()
    out = {"engine": spec.name, "_": "What tests/Drate_infrince.py --live --record saw each function do.",
           "image": image, "version": version,
           # What a proved engine was built from: its tag is local, and moves.
           **({"commit": built_from(image)} if spec.proved is not None else {}),
           "seen": {**(old.get("seen", {}) if same else {}),
                    **{f: {"model": model.split("/")[-1], "on": today, "what": what} for f, what in seen.items()}}}
    out["seen"] = dict(sorted(out["seen"].items()))
    (ENGINES_DIR / spec.name / "proofs.json").write_text(json.dumps(out, indent=2) + "\n")


def check(a: Asked, run: Run) -> dict[str, Cell]:
    """What *run* checks, asked of one ready launch."""
    cells, seen = {}, {}
    for name in run.checks:
        try:
            seen[name] = CHECKS[name](a)
            cells[f"L14/{name}"] = Cell(PASS, seen[name])
        except Exception as exc:  # noqa: BLE001 - one broken function must not hide the next
            cells[f"L14/{name}"] = Cell(FAIL, str(exc) if isinstance(exc, Unmet) else f"{type(exc).__name__}: {exc}")
        a.live.say(f"{name}: {cells[f'L14/{name}']}")
    if a.live.record and seen:
        record(a.live, run.model, seen)
    return cells


def run_functions(live, model: str = "") -> dict[str, Cell]:
    """Every run of `RUNS` whose model has *model* in its name, one launch each."""
    cells: dict[str, Cell] = {}
    for run in (r for r in RUNS[live.engine] if model in r.model):
        live.model_id = run.model
        try:
            dep_id = live.launch(**{"model_id": run.model, **run.over})
        except spec_sweep.SweepError as exc:
            cells |= {f"L14/{c}": Cell(FAIL, str(exc)) for c in run.checks}
            continue
        try:
            row = live.wait_ready(dep_id)
            time.sleep(2.0)  # the gateway's list of what is serving is up to a second old
            cells |= check(Asked(live, dep_id, row["served_name"], live_cases.backend_origin(row), live.origin), run)
        except spec_sweep.SweepError as exc:
            cells |= {f"L14/{c}": Cell(FAIL, str(exc)) for c in run.checks}
        finally:
            spec_sweep.stop(live.origin, dep_id)
    return cells
