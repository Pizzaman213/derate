"""What a launch is doing right now, read off the programs' own words.

A deployment sits in LAUNCHING from the moment the launcher is invoked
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
the runtime announcing that it is dying. A launch whose engine exits would
otherwise be waited out for the full readiness timeout. Each engine's
`Markers.fatal` is deliberately short, and every literal in it is cited.

No marker table lives here. Each engine owns its own words --
`Drate_infrince/engines/<name>/__init__.py::MARKERS`, an `EngineSpec.markers`
-- and `from_runtime_log` is handed the table for the engine whose log it is
reading. Where each set came from (the image, the launch, the date) is cited
beside the table. The launcher's own half -- the image pull and the weight
download on each node -- is not read off text at all: `Drate_infrince/
launcher.py` reports it as `LaunchProgress` readings through `on_progress`
(`prepare.Reporter`), because it is the thing doing the work and knows the
phase and the fraction without a regex. What stays here is the ladder, the
reading, the fold (`advance`), the frame collapsing, and the failure dump
marks the manager and the UI split a `last_error` on.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from backend.models.Drate_infrince.engines.spec import Markers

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
    #: The runtime said it died. Only ever set from a marker the engine logs
    #: immediately before it stops -- `Markers.fatal`. A launch can fail
    #: without this (the container itself dying is caught elsewhere); nothing
    #: infers it from a line that merely looks alarming.
    fatal: bool = False
    #: Who said it: "launcher" for a reading the launcher made about its own
    #: work (the pull, the download), "runtime" for a line the engine printed,
    #: "derate" for the one sentence we write ourselves -- the handoff, where
    #: the container is up and has not said anything yet (manager.py). The
    #: halves cover different parts of the window and never overlap: the
    #: launcher's readings stop at the moment it posts the container, which is
    #: the moment a container log starts existing.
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


#: Longest line read for a phase; a runtime can print anything.
MAX_LINE_CHARS = 4096

#: `Fetching 16 files:  19%|█▉        | 3/16 [00:45<03:15, 15.0s/it]`
#:
#: huggingface_hub's own bar, as the download worker prints it. tqdm writes
#: full frames through a pipe -- verified, not assumed.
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

#: One sentence naming the cause of a launch failure and the fix, chosen by a
#: literal marker in the node agent's refusal -- same stance as `Markers.fatal`:
#: markers, never inference. The agent's own words are kept beneath it.
DOCKER_UNREACHABLE = (
    "Docker is not reachable from the node agent, so it cannot start the runtime "
    "container; the agent answered with docker's own reason above. In a container, "
    "mount the host's socket and restart: -v /var/run/docker.sock:/var/run/docker.sock "
    "(install.sh does this).")
IMAGE_MISSING = (
    "The runtime image is not in any registry this node can reach (manifest unknown). "
    "Pull or build it on this node, or point DERATE_VLLM_IMAGE / DERATE_SGLANG_IMAGE / "
    "DERATE_TTS_IMAGE at one that exists.")
_FAILURE_EXPLANATIONS: tuple[tuple[str, str], ...] = (
    ("dial unix /var/run/docker.sock", DOCKER_UNREACHABLE),
    ("Cannot connect to the Docker daemon", DOCKER_UNREACHABLE),
    ("failed to connect to the docker API", DOCKER_UNREACHABLE),
    ("manifest unknown", IMAGE_MISSING),
)


#: The lines `manager.py` writes between its own sentence(s) about a failed
#: launch and the dump under them: the launcher's output -- the node agent's
#: refusal, verbatim (`_fail_launch`) -- and the container's log tail
#: (`_post_mortem`). Everything before the first one is derate's to say;
#: everything after is a log, and the archived launch log carries all of it.
#: The UI splits on the same literals (`frontend/src/state/launchFailure.ts`),
#: so a change here is a change there.
LAUNCHER_OUTPUT_MARK = "\n--- launcher output ---\n"
BACKEND_LOG_MARK = "\n--- backend log tail ---\n"
FAILURE_DUMP_MARKS: tuple[str, ...] = (LAUNCHER_OUTPUT_MARK, BACKEND_LOG_MARK)


def failure_dump_at(text: str) -> tuple[int, str] | None:
    """Where the first dump starts in a `last_error`, and which marker opens it."""
    found = [(text.find(m), m) for m in FAILURE_DUMP_MARKS if m in text]
    return min(found) if found else None


def bound_failure(error: str, limit: int) -> str:
    """*error* cut to about *limit* characters, derate's own sentence kept whole.

    A failed launch's `last_error` is derate's sentence(s), then a marker, then
    a dump -- the launcher's output or the container's 200-line log tail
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


#: A CSI escape. Forced onto a pipe (`TQDM_POSITION=-1`, in the env file
#: `container.py` writes), tqdm ends every frame with a cursor-up `\x1b[A` and
#: no newline, so the next print lands on the same line. The cursor-up is
#: therefore a line END, and every other escape is a stray glyph on a screen.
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


def _fraction(line: str, shards_re: re.Pattern[str] | None) -> float | None:
    """How far through, when the program printed a count of its own work."""
    match = shards_re.search(line) if shards_re is not None else None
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
    text: str,
    markers: tuple[tuple[str | re.Pattern[str], str], ...],
    source: str,
    *,
    shards_re: re.Pattern[str] | None = None,
) -> LaunchProgress | None:
    """The newest line that matches a marker, or None if none does."""
    for line in reversed(_lines(text)):
        for marker, phase in markers:
            if _matches(marker, line):
                return LaunchProgress(
                    phase=phase,
                    status=line,
                    fraction=_fraction(line, shards_re),
                    eta_s=_eta(line),
                    source=source,
                )
    return None


def from_runtime_log(text: str, markers: Markers) -> LaunchProgress | None:
    """Read the container log: the load onto the GPU and the engine start.

    *markers* are the engine's own (`EngineSpec.markers`): which lines mean
    loading, which mean starting, which mean the engine is dying, and the
    regex that reads its shard count. This module owns no marker table -- an
    engine's words belong to the engine, in `Drate_infrince/engines/<name>/`.

    A line saying the engine has died wins over any progress line in the same
    text, wherever it sits in it. Progress markers are read newest-first
    because the newest is what is happening; a death is not a step, it is the
    end, and a shard count printed after it does not undo it.
    """
    for line in _lines(text):
        for marker in markers.fatal:
            if marker in line:
                return LaunchProgress(
                    phase="starting", status=line, source="runtime", fatal=True
                )
    table = tuple((m, "loading") for m in markers.loading) + tuple(
        (m, "starting") for m in markers.starting
    )
    shards_re = re.compile(markers.shards_re) if markers.shards_re else None
    return _classify(text, table, "runtime", shards_re=shards_re)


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


def not_in_launcher_dump(last_error: str, lines: list[str]) -> list[str]:
    """*lines* less every one the `last_error`'s launcher-output dump already holds.

    A launch the launcher itself refused is told twice: its lines streamed into
    the log buffer one by one, and the agent's answer handed back as the
    error's `raw`, which `_fail_launch` puts under `LAUNCHER_OUTPUT_MARK`. The
    archived log carried both, so every such failed launch read as the same
    lines twice. The dump keeps the indentation the buffer's `clean_lines`
    loses, so it is the copy that stays; a buffer line it does not hold -- a
    front the raw was cut from, a line from the container -- is still
    returned, so nothing is dropped. Compared stripped, because only the
    indentation differs.
    """
    at = last_error.find(LAUNCHER_OUTPUT_MARK)
    if at < 0:
        return lines
    dump = last_error[at + len(LAUNCHER_OUTPUT_MARK):]
    end = dump.find(BACKEND_LOG_MARK)
    if end >= 0:
        dump = dump[:end]
    held = {ln.strip() for ln in dump.splitlines() if ln.strip()}
    return [ln for ln in lines if ln.strip() not in held]
