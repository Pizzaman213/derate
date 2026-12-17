"""Is `engines/ds4/models.json` still what the pinned ds4 loads?

    python3 -m tests.ds4_models --check            # the list against the image's own
    python3 -m tests.ds4_models --prove ds4f-q2    # launch it, fill it, write its row
    python3 -m tests.ds4_models --prove ds41f-q2 --args='--ssd-streaming --ssd-streaming-cache-experts 64GB'
    python3 -m tests.ds4_models --prove glm53-q2 --function images --file REPO FILE COMMIT
    python3 -m tests.ds4_models --prove ds4f-q2 --function drafting --file REPO FILE COMMIT \
        --args='--dspark --mtp-model {file}'
    python3 -m tests.ds4_models --prove ds4f-q2 --together drafting=on saved_chats=16

ds4 has no releases and says it may drop models. Its `download_model.sh` is the
only list it keeps, and the image carries the copy from the commit it was built
from, so the two are compared rather than trusted to agree. A target upstream
offers and nobody has launched here is named, and is not a failure: derate
refuses it until it is proved.

`--function` adds one of `engines/ds4/functions.py` to a row `--prove` has
written: the same launches with it on, what they took beyond the row's own
peaks, and what each kind of answer sped up to. Its last choice is the one
launched, and the others, which take no more, are charged the same.
`--together` launches several at once. What they took beyond the sum the gate
charges is written to the row, and charged from then on.

`--prove` needs the file in this machine's Hugging Face cache and the machine
to itself: it reads what the launch takes off `MemAvailable`, which moves by a
GiB or so with everything else running. Each case is run twice and the higher
peak kept. A launch that leaves less than `FLOOR` free is stopped, not
recorded.

Exits 1 when a row is wrong, or a target could not be proved; 0 otherwise.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import math
import os
import re
import shlex
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path

from backend.cluster.registry.modelcache import cache_dir, folder_for
from backend.cluster.registry.telemetry import read_host_memory
from backend.models.Drate_infrince.engines import functions
from backend.models.Drate_infrince.engines.ds4 import READING, SPEC
from backend.models.Drate_infrince.engines.ds4 import command as ds4_command

MODELS = Path(ds4_command.__file__).parent / "models.json"
IMAGE = SPEC.default_image
SCRIPT = "/usr/local/share/ds4/download_model.sh"

#: Its file-name variables and its `case "$MODEL"` block, and nothing that
#: downloads: run once per target, in the image's own shell, with no network.
LIST_TARGETS = r"""
names=$(sed '/^ROOT=/,$d; /^set -e/d' "$0")
arms=$(sed -n '/^case "\$MODEL" in/,/^esac/p' "$0")
for MODEL in $(sed -n 's|^  ./download_model.sh \([a-z0-9-]*\) .*|\1|p' "$0" | sort -u); do
  ( eval "$names"; MODEL_FILES=; eval "$arms" >/dev/null 2>&1
    echo "$MODEL" "$REPO" ${MODEL_FILES:-$MODEL_FILE} )
done
"""


def upstream(image: str) -> dict[str, tuple[str, tuple[str, ...]]]:
    """target -> (repo, files), as the image's own copy of the script has it."""
    out = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", image,
         "-c", LIST_TARGETS, SCRIPT],
        check=True, capture_output=True, text=True, timeout=60,
    ).stdout
    rows = [line.split() for line in out.splitlines() if line.strip()]
    return {target: (repo, tuple(files)) for target, repo, *files in rows}


def built_from(image: str) -> str:
    """The ds4 commit the image says it was built from."""
    return subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "ds4-server", image, "--version"],
                          check=True, capture_output=True, text=True, timeout=60).stdout.split()[-1]


def unnamed_flags(image: str) -> list[str]:
    """Settings the image's own help lists and `engines/ds4/functions.py` does not."""
    text = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "ds4-server", image,
                           "--help", "all"], check=True, capture_output=True, text=True, timeout=60).stdout
    named = {flag for f in SPEC.functions for flag in f.flags}
    return sorted(set(re.findall(r"--[a-z][a-z0-9-]+", text)) - named)


def compare(
    rows: list[dict], theirs: dict[str, tuple[str, tuple[str, ...]]], commit: str,
) -> tuple[list[str], list[str]]:
    """(what is wrong, what is merely unproved)."""
    wrong = []
    for row in rows:
        if row["commit"] != commit:
            wrong.append(f"{row['target']}: measured on ds4 {row['commit'][:12]}, and this image is {commit[:12]}. "
                         "Prove it again.")
            continue
        found = theirs.get(row["target"])
        if found is None:
            wrong.append(f"{row['target']}: ds4 no longer offers it. Remove the row.")
        elif found != (row["repo"], (row["file"],)):
            wrong.append(
                f"{row['target']}: ds4 now loads {found[0]}/{' + '.join(found[1])}, "
                f"and the row proves {row['repo']}/{row['file']}. Prove it again."
            )
    proved = {row["target"] for row in rows}
    return wrong, sorted(set(theirs) - proved)


#: (context, sessions) a model is tried at; one that does not fit is left out.
CASES = ((8192, 1), (65536, 1), (131072, 1), (65536, 2))
REPEATS = 2
GIB = 2**30
#: Above earlyoom's line on a Spark (about 6 GiB), which kills whatever is
#: largest, ours or not.
FLOOR = 7 * GIB
PORT = 18912
NAME = "ds4-prove"
#: What holds memory of its own, so is launched at the longest window as well.
#: `--together` is what holds the rest to their charge there.
HOLDS_MEMORY = ("drafting", "images", "expert_cache")
#: What drafting does depends on how predictable the answer is.
PROMPTS = {
    "prose": "Write 300 words about how rivers shape the land around them.",
    "code": "Write a complete C hash table with string keys, insert, find, delete and a test main. Output only C code.",
    "JSON": "Return a JSON array of 15 objects for a shop's products with fields id, name, price, stock, tags. Output only JSON.",
}


def available() -> int:
    memory = read_host_memory()
    if memory is None:
        raise RuntimeError("this machine's free memory cannot be read")
    return memory.available


def settled() -> int:
    """MemAvailable once ten readings in a row agree to a quarter GiB."""
    seen = [available()]
    for _ in range(180):
        time.sleep(1)
        seen.append(available())
        if len(seen) >= 10 and max(seen[-10:]) - min(seen[-10:]) < GIB // 4:
            return seen[-1]
    raise RuntimeError("memory never settled: something else is loading on this machine")


def chat(text: str, max_tokens: int, **more) -> dict:
    """One streamed chat: its token counts and decode speed."""
    body = {"model": NAME, "messages": [{"role": "user", "content": text}], "temperature": 0,
            "max_tokens": max_tokens, "stream": True, "stream_options": {"include_usage": True}, **more}
    body = {k: v for k, v in body.items() if v is not None}  # ds4 answers 400 to a null
    request = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/v1/chat/completions", json.dumps(body).encode(), {"content-type": "application/json"})
    first, usage = None, {}
    with urllib.request.urlopen(request, timeout=1800) as answer:
        for raw in answer:
            line = raw.decode().strip()
            if not line.startswith("data:") or line.endswith("[DONE]"):
                continue
            event = json.loads(line[5:])
            usage = event.get("usage") or usage
            if first is None and any((c.get("delta") or {}).get(k) for c in event.get("choices") or ()
                                     for k in ("content", "reasoning_content")):
                first = time.monotonic()
    took = time.monotonic() - first if first else 0
    made = usage.get("completion_tokens", 0)
    return {"prompt": usage.get("prompt_tokens", 0), "tps": (made - 1) / took if took and made > 1 else 0.0}


def words(session: int, count: int) -> str:
    return " ".join(f"w{(session * 7919 + k * 31) % 9973}" for k in range(count)) + "\nSummarise in one line."


def fill(context: int, sessions: int) -> None:
    """Every session's window at once, 95% full. Tokenizers differ, so one
    prompt far too long is sent first and its refusal says how it counted."""
    try:
        chat(words(0, context * 2), 64)
        raise RuntimeError(f"a prompt past {context} tokens was accepted")
    except urllib.error.HTTPError as exc:
        counted = json.loads(exc.read())["error"]["n_prompt_tokens"]
    count = int(context * 2 * 0.95 * (context - 64) / counted)
    out: dict[int, dict] = {}

    def one(i: int) -> None:
        with contextlib.suppress(Exception):
            out[i] = chat(words(i, count), 64)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(sessions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if len(out) != sessions or min(r["prompt"] for r in out.values()) < 0.85 * context:
        raise RuntimeError(f"the windows were not filled: {out}")


def speeds() -> dict[str, float]:
    """tok/s for each kind of answer, sampled as a client that says nothing
    gets it, and for reading about 6,000 tokens, which every window holds."""
    made = {kind: round(statistics.mean(chat(text, 300, temperature=None)["tps"] for _ in range(2)), 1)
            for kind, text in PROMPTS.items()}
    return {**made, READING: reading()}


def reading() -> int:
    """tok/s from sending 6,000 tokens to the first word back, over two of them.
    Tokenizers differ, so a short one is counted first."""
    count = 6000 * 200 // chat(words(6, 200), 1)["prompt"]
    started = time.monotonic()
    return round(sum(chat(words(i, count), 1)["prompt"] for i in (7, 8)) / (time.monotonic() - started))


def serve_command(model: str, context: int, sessions: int, args: Sequence[str]) -> list[str]:
    """What `engines/ds4/command.py` renders for a launch, off the same spec
    (test_ds4.py compares the two): a peak of another command is no charge.
    Only this machine can reach it, since it runs with no key."""
    return [*SPEC.binary, SPEC.model_arg, model, SPEC.served_name_arg, NAME, "--host", "127.0.0.1", "--port", str(PORT),
            SPEC.context_arg, str(context), *([SPEC.max_seqs_arg, str(sessions)] if sessions > 1 else []),
            *SPEC.fixed_args, *args]


def run(
    image: str, model: str, cache: Path, context: int, sessions: int, args: list[str], timed: bool = False,
) -> tuple[int, float, dict[str, float]] | None:
    """(peak bytes, decode tok/s, `speeds()` when *timed*) of one launch; None
    when it did not fit."""
    before, low, short = settled(), [available()], threading.Event()
    subprocess.run(
        ["docker", "run", "-d", "--name", NAME, "--network", "host", "--gpus", "all", "-v", f"{cache}:/models:ro",
         *(f"-e{k}={v}" for k, v in ds4_command.NO_SPARE_COPY.items()), image,
         *serve_command(f"/models/{model}", context, sessions, args)],
        check=True, capture_output=True)
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.5):
            low.append(available())
            if low[-1] < FLOOR:
                short.set()
                subprocess.run(["docker", "kill", NAME], capture_output=True)
                return

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        for _ in range(600):
            running = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", NAME],
                                     capture_output=True, text=True).stdout.strip()
            if running != "true":
                break
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).close()
            except OSError:  # not up yet, and only here: a refused chat is a failure to show
                time.sleep(1)
                continue
            speed = chat("Write 200 words about rivers.", 300)["tps"]
            kinds = speeds() if timed else {}
            fill(context, sessions)
            return before - min(low), speed, kinds
        if short.is_set():
            return None
        logs = subprocess.run(["docker", "logs", "--tail", "5", NAME], capture_output=True, text=True)
        raise RuntimeError(f"it never answered:\n{logs.stdout}{logs.stderr}")
    except (OSError, RuntimeError):
        if short.is_set():
            return None
        raise
    finally:
        done.set()
        watcher.join()
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)


def in_cache(hub: Path, repo: str, file: str, revision: str = "*") -> Path:
    found = sorted((hub / folder_for(repo) / "snapshots").glob(f"{revision}/{file}"))
    if not found:
        raise SystemExit(f"FAIL: {repo}/{file} is not in {hub}. Fetch it first: hf download {repo} {file}"
                         + ("" if revision == "*" else f" --revision {revision}"))
    return found[-1]


def gib(peak: int) -> float:
    """Rounded up to a tenth: a charge is never under what was seen."""
    return math.ceil(peak / GIB * 10) / 10


def never_less(runs: list[dict]) -> list[dict]:
    """*runs*, none charged less than one with a shorter window and no more
    users: two launches of the same thing differ by a GiB or two."""
    return [{**r, "peak_gib": max(o["peak_gib"] for o in runs
                                  if o["context"] <= r["context"] and o["sessions"] <= r["sessions"])} for r in runs]


def chosen_args(row: dict, chosen: dict[str, str]) -> list[str]:
    """The flags a launch of *row* with *chosen* carries, off the same code."""
    model = next(m for m in SPEC.proved if m.model_id.endswith("/" + row["file"]))
    paths = {name: f"/models/{folder_for(f.repo)}/snapshots/{f.revision}/{f.file}"
             for name, f in functions.files(SPEC, model.model_id, chosen.items())}
    return functions.merge(model.args, functions.args(
        SPEC, model.model_id, chosen.items(), paths=paths, folder="/tmp/ds4-chats"))


def prove_function(target: str, name: str, image: str, args: list[str] | None, file: Sequence[str] | None) -> int:
    """Launch *target* with one function on, and write what it added and did to the row."""
    hub, data = cache_dir(), json.loads(MODELS.read_text())
    row = next((r for r in data["models"] if r["target"] == target), None)
    known = next((f for f in SPEC.functions if f.id == name and f.choices), None)
    if hub is None or row is None or known is None:
        print("FAIL: no Hugging Face cache here" if hub is None else f"FAIL: {target} has no row; --prove it first"
              if row is None else f"FAIL: {name!r} is not a function the operator picks")
        return 1
    if "speeds" not in row:
        print(f"FAIL: {target} has no speeds to compare with; --prove it again")
        return 1
    extra = {}
    if file:
        repo, path, revision = file
        held = in_cache(hub, repo, path, revision)
        extra = {"repo": repo, "file": path, "revision": revision, "bytes": held.stat().st_size}
    last = known.choices[-1]
    template = args or list(last.args)
    inside = f"/models/{held.relative_to(hub)}" if file else ""
    # What it needs on as well is on in both, so the difference is its own.
    base = chosen_args(row, {known.needs: functions.ON}) if known.needs else row.get("args", [])
    full = functions.merge(base, [{"{file}": inside, "{dir}": "/tmp/ds4-chats"}.get(a, a) for a in template])
    model = str(in_cache(hub, row["repo"], row["file"], row["revision"]).relative_to(hub))
    needed = row["functions"][known.needs]["choices"][functions.ON]["extra_gib"] if known.needs else 0
    single = {r["context"]: r["peak_gib"] for r in row["runs"] if r["sessions"] == 1}
    over, kinds = 0.0, {}
    # The shortest window, then the longest it fits at.
    for context in (min(single), *(sorted(set(single) - {min(single)}, reverse=True) if name in HOLDS_MEMORY else ())):
        got = run(image, model, hub, context, 1, full, timed=not kinds)
        if got is None:
            print(f"{target} with {name} does not fit at {context}", flush=True)
            if not kinds:
                return 1
            continue
        first, kinds = not kinds, kinds or got[2]
        over = max(over, gib(got[0]) - single[context] - needed)
        print(f"{target} {name}={last.value} {context}: {got[0] / GIB:.1f} GiB, {got[2] or ''}", flush=True)
        if not first:
            break
    old = row.get("functions", {}).get(name, {})
    entry = {
        "measured_on": datetime.date.today().isoformat(),
        **({"file": extra} if extra else {}),
        "choices": {c.value: {"extra_gib": round(over, 1), **({"args": args} if args else {})}
                    for c in known.choices[1:]},
        # With it on. Without it is the row's `speeds`, or what it needs on.
        "tps": kinds,
        # Read off ds4's source and draft log by hand, and what `together` found.
        **{k: old[k] for k in ("not_with", "together_gib") if k in old},
    }
    row["functions"] = {**row.get("functions", {}), name: entry}
    MODELS.write_text(json.dumps(data, indent=2) + "\n")
    print(f"wrote {name} on {target}: {entry['choices'][last.value]['extra_gib']} GiB more, {entry['tps']}")
    return 0


def together(target: str, image: str, chosen: dict[str, str]) -> int:
    """Every one of *chosen* at once, at the longest window it fits at. What
    it took beyond the sum the gate charges is written down, and charged."""
    hub, data = cache_dir(), json.loads(MODELS.read_text())
    row = next((r for r in data["models"] if r["target"] == target), {})
    unmeasured = [f"{f}={v}" for f, v in chosen.items()
                  if v not in row.get("functions", {}).get(f, {}).get("choices", {})]
    if hub is None or unmeasured:
        print("FAIL: no Hugging Face cache here" if hub is None else
              f"FAIL: nobody has measured {', '.join(unmeasured)} on {target}; --function it first")
        return 1
    measured = {f: row["functions"][f] for f in chosen}
    extra = sum(m["choices"][chosen[f]]["extra_gib"] + m.get("together_gib", 0) for f, m in measured.items())
    model = str(in_cache(hub, row["repo"], row["file"], row["revision"]).relative_to(hub))
    for window in sorted((r for r in row["runs"] if r["sessions"] == 1), key=lambda r: -r["context"]):
        got = run(image, model, hub, window["context"], 1, chosen_args(row, chosen), timed=True)
        charge = window["peak_gib"] + extra
        if got is not None:
            print(f"{target} {window['context']} {chosen}: {got[0] / GIB:.1f} GiB of the {charge:.1f} the gate charges, {got[2]}")
            if (short := round(gib(got[0]) - charge, 1)) > 0:
                # The one that takes most carries it, so the sum covers this launch.
                most = max(chosen, key=lambda f: measured[f]["choices"][chosen[f]]["extra_gib"])
                measured[most]["together_gib"] = round(measured[most].get("together_gib", 0) + short, 1)
                MODELS.write_text(json.dumps(data, indent=2) + "\n")
                print(f"charged the {short} GiB over to {most}")
            return 0
        print(f"{target} with {chosen} does not fit at {window['context']}", flush=True)
    print(f"FAIL: {target} with {chosen} fits at no window")
    return 1


def prove(
    target: str, image: str, theirs: dict[str, tuple[str, tuple[str, ...]]], args: list[str] | None, disk: dict,
    users: int | None = None,
) -> int:
    if target not in theirs:
        print(f"FAIL: ds4 has no target {target!r}; it offers {', '.join(sorted(theirs))}")
        return 1
    repo, files = theirs[target]
    if len(files) != 1:
        print(f"FAIL: {target} is {len(files)} files, and a row is one")
        return 1
    hub = cache_dir()
    if hub is None:
        print("FAIL: this machine has no Hugging Face cache")
        return 1
    found = in_cache(hub, repo, files[0])
    data = json.loads(MODELS.read_text())
    old = next((row for row in data["models"] if row["target"] == target), {})
    args = old.get("args", []) if args is None else args
    size, runs, tps, kinds = found.stat().st_size, [], [], {}
    # What the repository's `blobs/` calls a file this size. Not `resolve()`: a
    # newer hub library makes that blob a link too, into a store with names of its own.
    sha256 = Path(os.readlink(found)).name
    commit = built_from(image)
    # The same launch takes a GiB or two more on another day, so a higher peak
    # already seen on this ds4, with this file and these flags, stands.
    same = (old.get("commit"), old.get("sha256"), old.get("args", [])) == (commit, sha256, args)
    seen = {(r["context"], r["sessions"]): r["peak_gib"] for r in old.get("runs", []) if same}
    for context, sessions in CASES:
        if users not in (None, sessions):
            runs += [r for r in old.get("runs", []) if same and (r["context"], r["sessions"]) == (context, sessions)]
            continue
        tries = []
        for _ in range(REPEATS):
            tries.append(run(image, str(found.relative_to(hub)), hub, context, sessions, args,
                             timed=sessions == 1 and not kinds))
            print(f"{target} {context} x{sessions}:", "does not fit" if tries[-1] is None else
                  f"{tries[-1][0] / GIB:.1f} GiB, {tries[-1][1]:.1f} tok/s", flush=True)
            if tries[-1] is None:
                break
            kinds = kinds or tries[-1][2]
        if None in tries:
            # Less memory is free today; that it ran on another day still holds.
            if (context, sessions) in seen:
                runs.append({"context": context, "sessions": sessions, "peak_gib": seen[(context, sessions)]})
            continue
        runs.append({"context": context, "sessions": sessions,
                     "peak_gib": max(gib(max(t[0] for t in tries)),
                                     seen.get((context, sessions), 0))})
        tps += [t[1] for t in tries]
    if not runs or not kinds and not (same and old.get("speeds")):
        print(f"FAIL: {target} fits at none of {CASES}; no row written" if not runs else
              f"FAIL: {target} was not timed for one user; --prove it without --users")
        return 1
    # What somebody read off ds4's startup lines, or at least what cannot have
    # been in memory when the launch took less than the file.
    disk = disk or ({k: old[k] for k in ("disk_gib", "disk_from") if k in old} if same else {}) or {
        "disk_gib": max(0, round(size / GIB - min(r["peak_gib"] for r in runs))),
        "disk_from": "the file, less the smallest peak"}
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                         check=True, capture_output=True, text=True).stdout.splitlines()[0].strip()
    row = {
        "target": target, "commit": commit, "repo": repo, "file": files[0],
        "revision": found.relative_to(hub).parts[2], "bytes": size,
        "sha256": sha256,
        "gpu_name": gpu, "measured_on": datetime.date.today().isoformat(),
        "decode_tps": round(min(tps)) if kinds else old["decode_tps"], "speeds": kinds or old["speeds"],
        **({"others_tps": old["others_tps"]} if same and "others_tps" in old else {}),
        **disk,
        **({"args": args} if args else {}),
        "runs": never_less(runs),
        **({"functions": old["functions"]} if same and "functions" in old else {}),
    }
    data["models"] = sorted([r for r in data["models"] if r["target"] != target] + [row], key=lambda r: r["target"])
    MODELS.write_text(json.dumps(data, indent=2) + "\n")
    print(f"wrote {target} to {MODELS}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    asked = parser.add_mutually_exclusive_group(required=True)
    asked.add_argument("--check", action="store_true")
    asked.add_argument("--prove", metavar="TARGET")
    parser.add_argument("--args", help="ds4-server flags this model needs, kept in its row and repeated at every "
                        "launch; left out, the row's own")
    parser.add_argument("--disk", nargs=2, metavar=("GIB", "WHERE"), help="how much of the file stays on disk while "
                        "it answers, and how you know; left out, the file less the smallest peak")
    parser.add_argument("--users", type=int, help="launch --prove's cases with this many users only, and keep the others")
    parser.add_argument("--function", metavar="ID", help="measure this function on --prove's target")
    parser.add_argument("--file", nargs=3, metavar=("REPO", "FILE", "COMMIT"), help="what --function loads beside the model")
    parser.add_argument("--together", nargs="+", metavar="ID=CHOICE", help="launch --prove's target with all of these on")
    parser.add_argument("--image", default=IMAGE)
    args = parser.parse_args()
    theirs = upstream(args.image)
    if not theirs:
        print(f"FAIL: {SCRIPT} in {args.image} listed no models; its layout has changed")
        return 1
    if args.prove and args.function:
        return prove_function(args.prove, args.function, args.image, args.args and shlex.split(args.args), args.file)
    if args.prove and args.together:
        return together(args.prove, args.image, dict(pair.split("=", 1) for pair in args.together))
    if args.prove:
        return prove(args.prove, args.image, theirs, args.args and shlex.split(args.args),
                     {"disk_gib": int(args.disk[0]), "disk_from": args.disk[1]} if args.disk else {}, args.users)
    rows = json.loads(MODELS.read_text())["models"]
    wrong, unproved = compare(rows, theirs, built_from(args.image))
    unnamed = unnamed_flags(args.image)
    for line in wrong:
        print("FAIL", line)
    print(f"{len(rows) - len(wrong)} of {len(rows)} proved rows match; ds4 offers {len(theirs)} targets")
    print("not proved here, so refused:", ", ".join(unproved))
    if unnamed:
        print("FAIL: engines/ds4/functions.py names no function for", ", ".join(unnamed))
    return 1 if wrong or unnamed else 0


if __name__ == "__main__":
    sys.exit(main())
