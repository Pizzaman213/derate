"""What a launch is doing right now, read off the launcher's own words.

A deployment sits in LAUNCHING from the moment `sparkrun run` is invoked
until the backend answers a health probe, and on a first launch that is
twenty minutes of one unchanging word. It is not one thing: a 24.4 GB container
image is pulled, the weights are fetched onto the node, the runtime reads them
onto the GPU, and then it compiles and captures CUDA graphs before it will
answer anything. Those fail differently, take different lengths of time and
want different patience, and until this module existed the product could only
say "launching" through all four.

**Nothing here invents a number or a sentence.** Every phase below is set by a
literal marker one of two programs printed, and the sentence shown to a person
is that program's own line, passed through. An unrecognized line changes
nothing: the phase stands and the previous sentence stands, because the
alternative -- treating the newest line as the current activity -- puts a
stack-trace fragment or a tokenizer warning on screen captioned as progress.

**Every number here was printed by the program doing the work.** Two of the
four steps count themselves, and both do it with a tqdm bar: the model
downloader ("Fetching 16 files: 19%|...| 3/16 [00:45<03:15]") and the
checkpoint loader ("5/11"). Their fractions are read from those counts and
their estimated time from tqdm's own remaining field -- an estimate made by
the thing being estimated. Nothing is extrapolated: there is no fraction and
no ETA for the image pull, the compile or the graph capture, because none of
them reports a total, and a bar filling at a rate this file made up is read as
an estimate and planned around.

One class of line is not progress at all and is read first rather than last:
the runtime announcing that it is dying. A launch whose engine exits inside a
container that sleeps forever otherwise looks alive to everything else in the
system, and is waited out for the full readiness timeout. `_RUNTIME_FATAL`
below is deliberately short, and every literal in it is cited.

Where the markers come from, so a version bump can be checked rather than
guessed:

  sparkrun 0.2.40   two sources, and they disagree -- the package's own
                    format strings (`Pulling image:`, `Ensuring model ...
                    locally`, `Distributing model`) and the step headers a
                    real `sparkrun run --dry-run --no-follow` prints on a
                    non-tty (`[2/6] Building image`, `[5/6] Launching vllm
                    runtime`). Neither set is in the other. Matching only the
                    first would report `preparing` through a whole launch.
  vLLM              read out of the image this project launches,
                    ghcr.io/spark-arena/dgx-vllm-eugr-nightly (vLLM
                    0.28.1rc1.dev462, torch 2.13.0+cu130): `Starting to load
                    model`, `Loading safetensors checkpoint shards`,
                    `Loading weights took`, `Compiling a graph for compile
                    range`, `Capturing CUDA graphs`, `Available KV cache
                    memory`, `init engine (profile, create kv cache, warmup
                    model)`.
  SGLang            read out of a real launch, not guessed: Qwen/Qwen3-0.6B
                    on scitrera/dgx-spark-sglang:0.5.9-t5 (sglang reports its
                    own version as "0.0.0" -- a vendor-image defect, not a
                    fact about the launch -- torch 2.10.0, cuda 13.1), on a
                    DGX Spark, 2026-09-10. The progress markers below are
                    still absent -- the launch never reached `starting`, so
                    there was nothing to verify a "loading" or "starting"
                    phase against -- but the fatal ones are not: see
                    `_RUNTIME_FATAL`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

#: The phases a launch goes through, in order. `serving` is not set from a log
#: line -- the health probe decides it, and a runtime that says it is ready is
#: not the same thing as a port that answers.
PHASES: tuple[str, ...] = ("preparing", "downloading", "loading", "starting", "serving")

#: The captions live in the UI (`derate/core/frontend/src/state/launchPhase.ts`), not here. This
#: side owns the vocabulary and the order; the words a person reads are the
#: screen's business, and a second copy of them on the wire is a second copy to
#: keep in step.


def rank(phase: str | None) -> int:
    """Position in the ladder, or -1 for a phase nobody recognises."""
    try:
        return PHASES.index(phase or "")
    except ValueError:
        return -1


@dataclass(frozen=True)
class LaunchProgress:
    """One reading. `status` is verbatim; `fraction` is None unless measured."""

    phase: str
    status: str
    fraction: float | None = None
    #: Seconds remaining, as the program doing the work reported them.
    #:
    #: Never computed here. Both the model downloader and the checkpoint
    #: loader are tqdm bars, and tqdm prints its own estimate in every frame
    #: (`[00:45<03:15, 15.0s/it]`); this reads the second field. An estimate
    #: from the thing measuring itself is worth showing. One this file
    #: extrapolated from a rate it also invented is exactly what the project
    #: refuses -- people plan around it.
    eta_s: float | None = None
    #: The runtime said it died. Only ever set from a marker that vLLM logs
    #: immediately before it stops -- see _RUNTIME_FATAL. A launch can fail
    #: without this (the container itself dying is caught elsewhere); nothing
    #: infers it from a line that merely looks alarming.
    fatal: bool = False
    #: Who said it: "sparkrun" or "runtime" for a line one of them printed,
    #: "derate" for the one sentence we write ourselves -- the handoff, where
    #: the container is up and has not said anything yet (manager.py). The two
    #: programs cover different halves of the window and never overlap:
    #: sparkrun's output stops at the moment it hands off, which is the moment
    #: a container log starts existing.
    source: str = "runtime"

    def as_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "status": self.status,
            "fraction": self.fraction,
            "eta_s": self.eta_s,
            "source": self.source,
            "fatal": self.fatal,
        }


#: `Loading safetensors checkpoint shards:  45% Completed | 5/11 [00:12<...]`
#: The pair is the runtime counting its own shards. The percentage beside it
#: is derived from the same pair and rounded, so the pair is what we read.
# The count may only start at the beginning of a digit run: without the
# lookbehind every position inside a long run is retried and backtracked, which
# is quadratic, under the GIL, on the coordinator's loop (R-4).
_SHARDS_RE = re.compile(r"checkpoint shards.*?(?<!\d)(\d+)\s*/\s*(\d+)")

#: Longest line read for a phase; a runtime can print anything.
MAX_LINE_CHARS = 4096

#: `Fetching 16 files:  19%|█▉        | 3/16 [00:45<03:15, 15.0s/it]`
#:
#: huggingface_hub's own bar, printed because sparkrun calls
#: `enable_progress_bars()` before `snapshot_download` (models/download.py).
#: It goes to stderr, which the launch stream merges, and tqdm writes full
#: frames through a pipe -- verified, not assumed.
#:
#: Files, not bytes: this is what the downloader counts, and the line beneath
#: it on screen says "3/16" so the denominator is never a mystery. The
#: per-file bars beside it are deliberately not matched -- one file's percent
#: is not the download's, and taking whichever arrived last would make the bar
#: jump between two different questions.
_FETCHING_RE = re.compile(r"Fetching \d+ files:\s*(\d+)%")

#: tqdm's `[{elapsed}<{remaining}, {rate}]`. The second field is the estimate,
#: in `MM:SS` or `H:MM:SS`, and is `?` before there is enough history for one.
_ETA_RE = re.compile(r"\[\d+:\d+(?::\d+)?<(\d+):(\d+)(?::(\d+))?[,\]]")

# -- the marker tables ----------------------------------------------------
#
# Substrings, except where a name sparkrun interpolates forces a pattern.
# Every one of them is a literal a program prints, and two sources were needed
# to get them right: the strings in sparkrun's package, and the lines a real
# `sparkrun run --dry-run --no-follow` actually put on a non-tty. They are not
# the same set. The step headers a person sees ("[2/6] Building image",
# "[5/6] Launching vllm runtime") never appear as literals in the source, and
# the detailed lines from the source ("Pulling image: ...", "Ensuring model
# ... is available locally") are printed underneath them by code paths a dry
# run skips. Both belong here: a launch prints the headers always and the
# detail only when there is work to do, so the headers keep the caption
# honest through the steps that turn out to be instant.

_SPARKRUN_MARKERS: tuple[tuple[str | re.Pattern[str], str], ...] = (
    # The weights, which is the long one and the one worth naming.
    ("Downloading model", "downloading"),
    ("Downloading GGUF model", "downloading"),
    ("Ensuring model", "downloading"),
    ("Distributing model", "downloading"),
    # huggingface_hub's own progress bar, which is where the only honest
    # estimate of when a download ends comes from. It arrives on stderr from
    # inside `sparkrun run`, so it is only readable at all because the launch
    # output is streamed rather than captured.
    (_FETCHING_RE, "downloading"),
    # The container image: 24.4 GB on a cold node (`docker images` on the
    # shipped tag), and indistinguishable from a
    # hang until it was named.
    ("Ensuring container image", "preparing"),
    ("Pulling image", "preparing"),
    ("Distributing image", "preparing"),
    ("Building image", "preparing"),
    ("Distributing resources", "preparing"),
    ("Distributing tuning configs", "preparing"),
    ("Syncing tuning configs", "preparing"),
    # `[1/6] Preparing`, which is a step header and not a sentence, so it is
    # anchored rather than matched anywhere in a line.
    (re.compile(r"^\[\d+/\d+\] Preparing"), "preparing"),
    # Handing off: everything sparkrun does before the runtime opens the
    # checkpoint is finished, so this is the load starting, not more
    # preparation. The container log takes over within seconds either way --
    # `_wait_for_ready` says the same thing the moment the call returns -- but
    # a caption that waits for the first log read spends those seconds naming
    # the step that just ended.
    ("Launching container", "loading"),
    (re.compile(r"Launching \w+ runtime"), "loading"),
    # A sub-step of "Launching <runtime> runtime" and printed after it. Not
    # loading in any literal sense, but the phase only moves forwards, so
    # calling it preparation would freeze the caption on the previous line
    # for as long as it takes -- and what it is really doing is on screen
    # underneath, in its own words.
    ("Detecting InfiniBand", "loading"),
    ("Executing serve command", "loading"),
    ("Launching Ray", "loading"),
    ("Starting head node serve", "loading"),
    ("Starting worker nodes", "loading"),
)

_RUNTIME_MARKERS: tuple[tuple[str | re.Pattern[str], str], ...] = (
    ("Loading safetensors checkpoint shards", "loading"),
    ("Loading pt checkpoint shards", "loading"),
    ("Starting to load model", "loading"),
    # Announces that loading FINISHED, so it belongs to what comes next. The
    # engine work after it -- compile, capture, KV profile -- is minutes on a
    # cold cache and was the least visible part of the whole launch.
    ("Loading weights took", "starting"),
    ("Compiling a graph for compile range", "starting"),
    ("torch.compile", "starting"),
    ("Capturing CUDA graphs", "starting"),
    ("Capturing cudagraphs", "starting"),
    ("Available KV cache memory", "starting"),
    ("init engine", "starting"),
    ("Application startup complete", "starting"),
    ("Uvicorn running on", "starting"),
    # llama.cpp's, read off a real launch rather than written from the source:
    # `ghcr.io/ggml-org/llama.cpp:server` (0.4.0-dev, build 10902, aarch64)
    # serving unsloth/Qwen3-0.6B-GGUF:Q4_K_M on this box, 2026-09-11. Its log
    # is prefixed with a timestamp and a severity (`0.06.717.405 I srv
    # llama_server: model loaded`), so every marker here is matched anywhere in
    # the line rather than anchored, exactly like the others above.
    ("load_model: loading model", "loading"),
    # Same rule as "Loading weights took": this says loading FINISHED, so it
    # belongs to the step after it. There is very little after it for this
    # runtime -- no compile, no graph capture -- which is why a llama.cpp
    # launch goes from `loading` to a port that answers in about a second.
    ("llama_server: model loaded", "starting"),
    ("srv    load_model: initializing", "starting"),
    ("llama_server: listening on", "starting"),
)

#: The runtime announcing its own death, which is not the same event as the
#: container dying and is the one the manager could not see.
#:
#: A solo launch runs the serve command inside a container that sleeps
#: forever, so when the engine exits the container stays up: `check-job` says
#: the workload is running, the port never answers, and the launch waits out
#: the full READY_TIMEOUT_S. On the box this was written on that is a launch
#: that died after thirty seconds and was watched for thirty minutes, with the
#: reason -- vLLM refusing to start because 49.56 of 121.69 GiB were free
#: against a 0.9 utilization target -- sitting in a log file nothing read.
#:
#: The first three are verified terminal in the shipped image: the first two
#: are logged in `run_engine_core`'s except block, one line above `raise e`,
#: and the third is the RuntimeError the API server raises when the core
#: process is gone. The fourth is not a message but the CLI entrypoint's own
#: frame (`sys.exit(main())` in `/usr/local/bin/vllm`): a config error caught
#: nowhere else unwinds the traceback all the way back to it, which happens
#: only when nothing downstream handled the exception and the interpreter is
#: about to run its default excepthook and exit -- true regardless of which
#: exception it was. It is what a launch whose `max_model_len` exceeded the
#: model's own `max_position_embeddings` printed: pydantic rejected the config
#: inside `create_engine_config`, before `EngineCore` ever forked, so none of
#: the first three ever fired and the launch waited out the full timeout
#: watching a container that was never going to answer.
#:
#: The fifth is ours, and it is here for the same reason the other four are
#: rather than by analogy with them. `derate/core/backend/models/runtimes/tts.py` does the
#: whole of its parse-load-build before `uvicorn.run`, so a checkpoint whose
#: remote code does not answer the three calls, a config with no codec, or a
#: `--tp 2` the server refuses all exit the process with no port ever bound --
#: the exact shape of failure this tuple exists to catch, in the one runtime
#: this repository writes and therefore the one that had no marker. It is a
#: verbatim copy of `runtimes.tts.FATAL_MARKER`; a copy rather than an import
#: because nothing outside a model container may import that module (torch and
#: transformers are its dependencies), and `tests/unit/test_tts_runtime.py` asserts
#: the two strings match so the copy cannot drift.
#:
#: The sixth and seventh are sglang's, and until 2026-09-10 this tuple had
#: none: no sglang container had ever been launched on a box that could watch
#: one die. A solo launch of Qwen/Qwen3-0.6B against
#: scitrera/dgx-spark-sglang:0.5.9-t5 found the gap directly -- the engine
#: crashed in `init_memory_pool` (`RuntimeError: Not enough memory. Please try
#: to increase --mem-fraction-static.`, a sizing bug fixed separately in
#: `deploy/manager.py::_launch_utilization`) and the deployment sat at
#: `state=launching, last_error=None` for the full timeout, because nothing in
#: this tuple matched a single line sglang printed.
#:
#: "Received sigquit from a child process. It usually means the child failed."
#: is sglang's own top-level process saying one of its workers (scheduler,
#: detokenizer, tokenizer manager) died -- general to WHICH child and WHY, the
#: same breadth `EngineCore encountered a fatal error.` gives vLLM. "Scheduler
#: hit an exception:" is narrower and fires first when it is specifically the
#: scheduler, the process that was dying in this launch -- kept for the same
#: reason vLLM gets three overlapping markers rather than one.
#:
#: Nothing else belongs in this tuple. A marker here ends a launch, so "looks
#: like an error" is not the bar -- "this line means the process is on its way
#: out" is.
_RUNTIME_FATAL: tuple[str, ...] = (
    "EngineCore failed to start.",
    "EngineCore encountered a fatal error.",
    "Engine core initialization failed.",
    'File "/usr/local/bin/vllm"',
    "fatal: the speech server failed to start.",
    "Received sigquit from a child process",
    "Scheduler hit an exception:",
    # llama.cpp's, and produced rather than predicted: running the pinned
    # image with `-m /nope/missing.gguf` prints ten lines of increasingly
    # general failure and ends with this one, immediately before the process
    # exits. It is the terminal statement of the set -- `load_model: failed to
    # load model` and `common_init_: failed to load model` are also printed
    # and are also terminal, but this is the one that says the server is
    # leaving rather than that a step failed.
    #
    # It matters more here than for the CUDA runtimes, because llama.cpp
    # reaches a serving port in about a second: a launch that is not going to
    # answer has already decided that by the time the first log read happens,
    # and without this marker it would be watched for the full
    # READY_TIMEOUT_S.
    "llama_server: exiting due to model loading error",
)

#: One sentence naming the cause of a launch failure and the fix, chosen by a
#: literal marker in the launcher's output -- same stance as _RUNTIME_FATAL:
#: markers, never inference. The output is kept beneath it, frames collapsed.
DOCKER_UNREACHABLE = (
    "Docker is not reachable from this node, so sparkrun cannot start the runtime "
    "container. In a container, mount the host's socket and restart: "
    "-v /var/run/docker.sock:/var/run/docker.sock (install.sh does this).")
IMAGE_MISSING = (
    "The runtime image is not in any registry this node can reach (manifest unknown). "
    "Pull or build it on this node, or point DERATE_VLLM_IMAGE / DERATE_SGLANG_IMAGE / "
    "DERATE_TTS_IMAGE at one that exists.")
_FAILURE_EXPLANATIONS: tuple[tuple[str, str], ...] = (
    ("dial unix /var/run/docker.sock", DOCKER_UNREACHABLE),
    ("failed to connect to the docker API", DOCKER_UNREACHABLE),
    ("manifest unknown", IMAGE_MISSING),
)


#: The lines `manager.py` writes between its own sentence(s) about a failed
#: launch and the dump under them: sparkrun's output (`_fail_launch`) and the
#: container's log tail (`_post_mortem`). Everything before the first one is
#: derate's to say; everything after is a log, and the archived launch log
#: carries all of it. The UI splits on the same literals
#: (`frontend/src/state/launchFailure.ts`), so a change here is a change there.
SPARKRUN_OUTPUT_MARK = "\n--- sparkrun output ---\n"
BACKEND_LOG_MARK = "\n--- backend log tail ---\n"
FAILURE_DUMP_MARKS: tuple[str, ...] = (SPARKRUN_OUTPUT_MARK, BACKEND_LOG_MARK)


def failure_dump_at(text: str) -> tuple[int, str] | None:
    """Where the first dump starts in a `last_error`, and which marker opens it."""
    found = [(text.find(m), m) for m in FAILURE_DUMP_MARKS if m in text]
    return min(found) if found else None


def bound_failure(error: str, limit: int) -> str:
    """*error* cut to about *limit* characters, derate's own sentence kept whole.

    A failed launch's `last_error` is derate's sentence(s), then a marker, then
    a dump -- sparkrun's output or the container's 200-line log tail
    (FAILURE_DUMP_MARKS). Cutting the whole string from the front
    used to drop the sentence and keep the last 1500 characters of a
    traceback, which for vLLM is `Engine core initialization failed. See root
    cause above` with the root cause cut off. So the sentence and the marker
    stay and only the dump under them is cut, from its FRONT: a log's last
    lines are the ones that say what died.

    A string with no marker, or a sentence that alone exceeds the limit, is
    cut from the front as before. Callers bound only an error longer
    than *limit* (`gateway/serialize.py::deployment_payload`, the list).
    """
    found = failure_dump_at(error)
    if found is not None:
        at, mark = found
        head = error[: at + len(mark)]
        dump = error[at + len(mark):]
        keep = limit - len(head)
        if keep > 0 and len(dump) > keep:
            return "%s... (%d characters cut -- the whole of it is in the log below)\n%s" % (
                head,
                len(dump) - keep,
                dump[-keep:],
            )
    return "... (%d characters cut -- the whole of it is in the log below)\n%s" % (
        len(error) - limit,
        error[-limit:],
    )


def explain_failure(raw: str) -> str | None:
    """First explanation whose marker appears anywhere in *raw*; None when none does."""
    for marker, why in _FAILURE_EXPLANATIONS:
        if marker in raw:
            return why
    return None



def _lines(text: str) -> list[str]:
    """Every line, newest last.

    Split on carriage returns as well as newlines: the shard loader is a tqdm
    bar, so its frames arrive as `\\r`-separated segments of one long line and
    only the last segment is the current one.
    """
    out: list[str] = []
    for chunk in text.replace("\r", "\n").split("\n"):
        stripped = chunk.strip()[:MAX_LINE_CHARS]
        if stripped:
            out.append(stripped)
    return out


#: A CSI escape. Forced onto a pipe (`TQDM_POSITION=-1`, sparkrun.py
#: `_launch_env`), tqdm ends every frame with a cursor-up `\x1b[A` and no
#: newline, so the next print -- `[3/6] Distributing model` -- lands on the
#: same line. The cursor-up is therefore a line END, and every other escape
#: is a stray glyph on a screen.
_CURSOR_UP_RE = re.compile(r"\x1b\[\d*A")
_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

#: tqdm's closing `[{elapsed}<{remaining}, {rate}]`, or `[{elapsed}, {rate}]`
#: for a bar with no total yet -- huggingface_hub's byte bar starts as
#: `Downloading (incomplete total...): 0.00B [00:00, ?B/s]` and ends as
#: `Download complete: : 998MB [00:10, 145MB/s]`, neither with a `%|`.
_TQDM_TAIL_RE = re.compile(r"\[\d+:\d{2}(?::\d{2})?(?:<[^\],\[]*)?, [^\]\[]*\]")


def clean_lines(text: str) -> list[str]:
    """*text* as the lines a terminal showed: split at newlines and at tqdm's
    cursor-up, other escapes and trailing whitespace stripped, blanks gone."""
    out: list[str] = []
    for part in _CURSOR_UP_RE.split(text):
        for raw in part.splitlines():
            line = _CSI_RE.sub("", raw).rstrip()
            if line.strip():
                out.append(line)
    return out


def bar_desc(line: str) -> str | None:
    """The description in front of a tqdm frame, or None if this is not one.

    `Fetching 16 files:  19%|...` and `Downloading (incomplete total...):
    45%|...` are bars redrawn frame after frame; everything before the first
    colon is what identifies which bar it is. The closing bracket is found
    with `rfind` and matched from there, so a hostile line costs one pass.
    """
    line = line.rstrip()
    if "%|" not in line:
        start = line.rfind("[")
        if start < 0 or not line.endswith("]") or not _TQDM_TAIL_RE.fullmatch(line, start):
            return None
    head, sep, _ = line.partition(":")
    return head.strip() if sep else None


#: How far back a frame may look for the earlier frame of its own bar.
#: huggingface_hub draws two at once -- the file count and, forced onto a
#: pipe, the bytes -- so the previous line is usually the OTHER bar.
BAR_LOOKBACK = 4

#: tqdm's elapsed field, the first thing inside a frame's closing bracket.
_ELAPSED_RE = re.compile(r"\[(?:(\d+):)?(\d+):(\d{2})[<,]")


def _elapsed(frame: str) -> int:
    """Seconds in a frame's `[elapsed<...` / `[elapsed, ...`, or 0."""
    m = _ELAPSED_RE.match(frame, max(0, frame.rfind("[")))
    return int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3]) if m else 0


def frame_slot(kept: Sequence[str], line: str) -> int | None:
    """Where in *kept* the newest *line* overwrites an earlier frame of the
    same bar, or None to append it.

    Walks back through a run of bar frames only: a frame never jumps above a
    line that was printed after it, so the log still reads in order. A bar
    that is done -- at 100%, or past its total so tqdm dropped the percent,
    which is how huggingface_hub's byte bar always ends (gzip-served files
    add bytes and no total) -- whose elapsed clock then RESTARTS is a new bar
    under the same name: a target and its speculative head download back to
    back with nothing printed between, and the first one's totals survive.
    `100%|` mid-download (tqdm prints it from 99.5%) keeps collapsing.
    """
    bar = bar_desc(line)
    if bar is None:
        return None
    for i in range(len(kept) - 1, max(-1, len(kept) - 1 - BAR_LOOKBACK), -1):
        held = bar_desc(kept[i])
        if held is None:
            return None
        if held == bar:
            done = "100%|" in kept[i] or "%|" not in kept[i]
            return None if done and _elapsed(line) < _elapsed(kept[i]) else i
    return None


def collapse_frames(text: str) -> str:
    """*text* as `frame_slot` would keep it: `clean_lines`, then each bar at
    its newest frame. For a launcher's WHOLE output kept as a failure's
    evidence -- with the byte bar on, an 1800 s download is ~2 MB of frames
    that would otherwise land verbatim in `last_error`."""
    kept: list[str] = []
    for line in clean_lines(text):
        slot = frame_slot(kept, line)
        if slot is None:
            kept.append(line)
        else:
            kept[slot] = line
    return "\n".join(kept)


def _fraction(line: str) -> float | None:
    """How far through, when the program printed a count of its own work."""
    match = _SHARDS_RE.search(line)
    if match:
        done, total = int(match.group(1)), int(match.group(2))
        return max(0.0, min(1.0, done / total)) if total > 0 else None
    match = _FETCHING_RE.search(line)
    if match:
        return max(0.0, min(1.0, int(match.group(1)) / 100.0))
    return None


def _eta(line: str) -> float | None:
    """Seconds remaining, if a tqdm bar on this line said so.

    `MM:SS` or `H:MM:SS`. A bar with nothing to go on prints `?`, which does
    not match and is therefore reported as no estimate rather than as zero.
    """
    match = _ETA_RE.search(line)
    if not match:
        return None
    parts = [int(p) for p in match.groups() if p is not None]
    if len(parts) == 3:
        hours, minutes, seconds = parts
    else:
        hours, (minutes, seconds) = 0, parts
    return float(hours * 3600 + minutes * 60 + seconds)


def _matches(marker: str | re.Pattern[str], line: str) -> bool:
    return bool(marker.search(line)) if isinstance(marker, re.Pattern) else marker in line


def _classify(
    text: str, markers: tuple[tuple[str | re.Pattern[str], str], ...], source: str
) -> LaunchProgress | None:
    """The newest line that matches a marker, or None if none does."""
    for line in reversed(_lines(text)):
        for marker, phase in markers:
            if _matches(marker, line):
                return LaunchProgress(
                    phase=phase,
                    status=line,
                    fraction=_fraction(line),
                    eta_s=_eta(line),
                    source=source,
                )
    return None


def from_launcher(text: str) -> LaunchProgress | None:
    """Read sparkrun's own output: the image, the weights, the handoff."""
    return _classify(text, _SPARKRUN_MARKERS, "sparkrun")


def from_runtime_log(text: str) -> LaunchProgress | None:
    """Read the container log: the load onto the GPU and the engine start.

    A line saying the engine has died wins over any progress line in the same
    text, wherever it sits in it. Progress markers are read newest-first
    because the newest is what is happening; a death is not a step, it is the
    end, and a shard count printed after it does not undo it.
    """
    for line in _lines(text):
        for marker in _RUNTIME_FATAL:
            if marker in line:
                return LaunchProgress(
                    phase="starting", status=line, source="runtime", fatal=True
                )
    return _classify(text, _RUNTIME_MARKERS, "runtime")


def advance(
    current: LaunchProgress | None, reading: LaunchProgress | None
) -> LaunchProgress | None:
    """Fold a new reading into what we already had, forwards only.

    A log tail is a window, not a stream: a slow poll can land after the
    interesting lines have scrolled out of it and come back with an older
    marker than the one before. Left alone that walks the phase backwards, and
    a stepper that un-ticks a step reads as something going wrong -- the same
    rule the setup screen already applied to its own inference.

    Within one phase the newest sentence always wins, because that is the
    sentence moving: "5/11" must be allowed to replace "3/11".
    """
    if reading is None:
        return current
    if current is None:
        return reading
    # A death is never held back by the ladder. It is the one reading that
    # says the launch is over rather than where it has got to.
    if reading.fatal:
        return reading
    if rank(reading.phase) < rank(current.phase):
        return current
    return reading


#: How `manager.py::_fail_launch` and `_post_mortem` head the dumps they append
#: to a failed launch's `last_error`.
_SPARKRUN_OUTPUT_MARK = "\n--- sparkrun output ---\n"
_BACKEND_LOG_MARK = "\n--- backend log tail ---\n"


def not_in_sparkrun_dump(last_error: str, lines: list[str]) -> list[str]:
    """*lines* less every one the `last_error`'s sparkrun-output dump already holds.

    A launch sparkrun itself failed is told twice: its output streamed into the
    log buffer line by line, and the same output handed back as the error's
    `raw`, which `_fail_launch` puts under the sparkrun-output marker. The
    archived log carried both, so every such failed launch read as the same
    50 lines twice. The dump keeps the indentation the buffer's `clean_lines`
    loses, so it is the copy that stays; a buffer line it does not hold -- a
    front the raw was cut from, a line from the container -- is still
    returned, so nothing is dropped. Compared stripped, because only the
    indentation differs.
    """
    at = last_error.find(_SPARKRUN_OUTPUT_MARK)
    if at < 0:
        return lines
    dump = last_error[at + len(_SPARKRUN_OUTPUT_MARK):]
    end = dump.find(_BACKEND_LOG_MARK)
    if end >= 0:
        dump = dump[:end]
    held = {ln.strip() for ln in dump.splitlines() if ln.strip()}
    return [ln for ln in lines if ln.strip() not in held]
