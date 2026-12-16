"""Is `engines/ds4/models.json` still what the pinned ds4 loads?

    python3 -m tests.ds4_models --check            # the list against the image's own
    python3 -m tests.ds4_models --prove ds4f-q2    # launch it, fill it, write its row
    python3 -m tests.ds4_models --prove ds41f-q2 --args='--ssd-streaming --ssd-streaming-cache-experts 64GB'

ds4 has no releases and says it may drop models. Its `download_model.sh` is the
only list it keeps, and the image carries the copy from the commit it was built
from, so the two are compared rather than trusted to agree. A target upstream
offers and nobody has launched here is named, and is not a failure: derate
refuses it until it is proved.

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
import shlex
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
from backend.models.Drate_infrince.engines.ds4 import SPEC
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


def chat(text: str, max_tokens: int) -> dict:
    """One streamed chat: its token counts and decode speed."""
    body = {"model": NAME, "messages": [{"role": "user", "content": text}], "temperature": 0,
            "max_tokens": max_tokens, "stream": True, "stream_options": {"include_usage": True}}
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


def serve_command(model: str, context: int, sessions: int, args: Sequence[str]) -> list[str]:
    """What `engines/ds4/command.py` renders for a launch, off the same spec
    (test_ds4.py compares the two): a peak of another command is no charge.
    Only this machine can reach it, since it runs with no key."""
    return [*SPEC.binary, SPEC.model_arg, model, SPEC.served_name_arg, NAME, "--host", "127.0.0.1", "--port", str(PORT),
            SPEC.context_arg, str(context), SPEC.max_seqs_arg, str(sessions), *SPEC.fixed_args, *args]


def run(
    image: str, model: str, cache: Path, context: int, sessions: int, args: list[str],
) -> tuple[int, float] | None:
    """(peak bytes, decode tok/s) of one launch; None when it did not fit."""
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
            with contextlib.suppress(OSError):
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).close()
                speed = chat("Write 200 words about rivers.", 300)["tps"]
                fill(context, sessions)
                return before - min(low), speed
            time.sleep(1)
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


def prove(
    target: str, image: str, theirs: dict[str, tuple[str, tuple[str, ...]]], args: list[str] | None, disk: dict,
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
    found = sorted((hub / folder_for(repo) / "snapshots").glob(f"*/{files[0]}"))
    if not found:
        print(f"FAIL: {repo}/{files[0]} is not in {hub}. Fetch it first: hf download {repo} {files[0]}")
        return 1
    data = json.loads(MODELS.read_text())
    old = next((row for row in data["models"] if row["target"] == target), {})
    args = old.get("args", []) if args is None else args
    size, runs, speeds = found[-1].stat().st_size, [], []
    # What the repository's `blobs/` calls a file this size. Not `resolve()`: a
    # newer hub library makes that blob a link too, into a store with names of its own.
    sha256 = Path(os.readlink(found[-1])).name
    commit = built_from(image)
    # The same launch takes a GiB or two more on another day, so a higher peak
    # already seen on this ds4, with this file and these flags, stands.
    same = (old.get("commit"), old.get("sha256"), old.get("args", [])) == (commit, sha256, args)
    seen = {(r["context"], r["sessions"]): r["peak_gib"] for r in old.get("runs", []) if same}
    for context, sessions in CASES:
        tries = []
        for _ in range(REPEATS):
            tries.append(run(image, str(found[-1].relative_to(hub)), hub, context, sessions, args))
            print(f"{target} {context} x{sessions}:", "does not fit" if tries[-1] is None else
                  f"{tries[-1][0] / GIB:.1f} GiB, {tries[-1][1]:.1f} tok/s", flush=True)
            if tries[-1] is None:
                break
        if None in tries:
            continue
        runs.append({"context": context, "sessions": sessions,
                     "peak_gib": max(math.ceil(max(peak for peak, _ in tries) / GIB * 10) / 10,
                                     seen.get((context, sessions), 0))})
        speeds += [speed for _, speed in tries]
    if not runs:
        print(f"FAIL: {target} fits at none of {CASES}; no row written")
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
        "revision": found[-1].relative_to(hub).parts[2], "bytes": size,
        "sha256": sha256,
        "gpu_name": gpu, "measured_on": datetime.date.today().isoformat(),
        "decode_tps": round(min(speeds)),
        **({"others_tps": old["others_tps"]} if same and "others_tps" in old else {}),
        **disk,
        **({"args": args} if args else {}),
        "runs": runs,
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
    parser.add_argument("--image", default=IMAGE)
    args = parser.parse_args()
    theirs = upstream(args.image)
    if not theirs:
        print(f"FAIL: {SCRIPT} in {args.image} listed no models; its layout has changed")
        return 1
    if args.prove:
        return prove(args.prove, args.image, theirs, args.args and shlex.split(args.args),
                     {"disk_gib": int(args.disk[0]), "disk_from": args.disk[1]} if args.disk else {})
    rows = json.loads(MODELS.read_text())["models"]
    wrong, unproved = compare(rows, theirs, built_from(args.image))
    for line in wrong:
        print("FAIL", line)
    print(f"{len(rows) - len(wrong)} of {len(rows)} proved rows match; ds4 offers {len(theirs)} targets")
    print("not proved here, so refused:", ", ".join(unproved))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
