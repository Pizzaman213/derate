"""Every engine x every function of the Drate_infrince launcher, checked for problems.

    python3 -m tests.Drate_infrince                       # hermetic: F1-F31, < 10 s
    python3 -m tests.Drate_infrince --engine vllm --json out.json
    python3 -m tests.Drate_infrince --regenerate          # rewrite EXPECTED.json
    python3 -m tests.Drate_infrince --image REF --engine vllm [--origin URL] [--node N]
    python3 -m tests.Drate_infrince --live [--origin http://localhost:18090] [--engine X] [--direct] [--nodes a,b]

One table per mode: rows are the engines (``vllm``, ``sglang``, ``llamacpp``, ``ds4``,
``tts``), columns are the function ids, cells are ``PASS``, ``FAIL(reason)``,
``REFUSED(sentence)`` or ``SKIP(why)``. The exit code is 1 on any FAIL. A SKIP
and a REFUSED are each counted on their own summary line and never folded into
PASS -- the rule every verifier in this repo follows (CLAUDE.md: a skip is never
a pass).

The default mode renders one ``LaunchContext`` per engine per case
(``tests/Drate_infrince_data/contexts.json``) and holds the result against
``tests/Drate_infrince_data/EXPECTED.json``. Drift fails in both directions and
is reported as two events, like ``tests/model_sweep.py``: a render that changed
or a new refusal is a regression; a refusal that now renders is an improvement
to review and ``--regenerate``. ``tests/unit/test_Drate_infrince.py`` runs this
mode in-process on every suite run.

``--image`` is the pre-pin check: ``POST /api/engines/{engine}/verify`` on a
running coordinator, which is ``pinjob.verify_image`` on the node's own
agent -- the same proof the pin job runs before it writes a pin. ``--live``
drives a running coordinator through its launch path. The case builders live
in ``tests/Drate_infrince_data/cases.py`` and ``live_cases.py``; this file is
the CLI, the table and the two drivers.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from tests.Drate_infrince_data import cases
from tests.Drate_infrince_data.cases import ENGINES, EXPECTED, FAIL, PASS, REFUSED, SKIP, Case, Cell

#: The outcome kinds, in the order the summary line prints them.
STATUSES: tuple[str, ...] = (PASS, REFUSED, SKIP, FAIL)


# --------------------------------------------------------------------------
# The record and the drift
# --------------------------------------------------------------------------


@dataclass
class Drift:
    """Two lists because they are two events (``model_sweep.Drift``): a
    regression is a bug, an improvement is a diff to review and regenerate."""

    regressions: list[str] = field(default_factory=list)
    improvements: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.regressions or self.improvements)

    def render(self) -> str:
        lines = []
        if self.regressions:
            lines.append(f"{len(self.regressions)} REGRESSION(S) -- a render or a refusal changed:")
            lines += [f"  {line}" for line in self.regressions]
        if self.improvements:
            lines.append(
                f"{len(self.improvements)} improvement(s) -- a refusal now renders. "
                f"Review, then `python3 -m tests.Drate_infrince --regenerate`:"
            )
            lines += [f"  {line}" for line in self.improvements]
        return "\n".join(lines)


def run_hermetic(engines: tuple[str, ...] = ENGINES) -> tuple[dict[str, dict[str, Cell]], list[Case]]:
    """``({engine: {sub_id: Cell}}, cases)``, before any comparison."""
    defaults, case_list = cases.load_cases()
    return {engine: cases.run_engine(engine, defaults, case_list) for engine in engines}, case_list


def records_of(table: dict[str, dict[str, Cell]]) -> dict[str, dict[str, dict]]:
    """What ``EXPECTED.json`` holds: every cell that carries a record."""
    return {
        engine: {sub_id: cell.record for sub_id, cell in row.items() if cell.record is not None}
        for engine, row in table.items()
    }


def compare(table: dict[str, dict[str, Cell]], expected: dict) -> Drift:
    """Hold every recorded cell against *expected*; a drifted cell becomes a
    FAIL in place, naming the kind of drift. Returns the two lists."""
    found = Drift()
    for engine, row in table.items():
        want_row = expected.get(engine) or {}
        for sub_id, cell in row.items():
            if cell.record is None:
                continue
            moved = cases.drift(engine, sub_id, cell.record, want_row.get(sub_id))
            if moved is None:
                continue
            kind, sentence = moved
            (found.regressions if kind == "regression" else found.improvements).append(sentence)
            cell.status, cell.detail = FAIL, f"{kind}: {sentence.split(chr(10))[0]}"
        for sub_id in sorted(set(want_row) - set(row)):
            found.regressions.append(f"{engine} {sub_id}: in {EXPECTED.name} but no case produces it; regenerate")
    return found


def load_expected() -> dict:
    if not EXPECTED.is_file():
        return {}
    return json.loads(EXPECTED.read_text())


def hermetic(engines: tuple[str, ...], expected: dict | None = None) -> tuple[dict, list[Case], Drift]:
    """The whole default mode in-process: run, compare, return. The unit test
    calls this with a mutated *expected* to prove a drift is reported."""
    table, case_list = run_hermetic(engines)
    found = compare(table, load_expected() if expected is None else expected)
    if not EXPECTED.is_file() and expected is None:
        found.regressions.append(
            f"{EXPECTED.name} does not exist; run `python3 -m tests.Drate_infrince --regenerate` and review it"
        )
    return table, case_list, found


# --------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------


def fold(cells: dict[str, Cell]) -> str:
    """One word for a column that may hold several variants. FAIL and SKIP
    win over everything; a column refused in every variant is REFUSED; one
    refused in some is MIXED -- never PASS."""
    statuses = [c.status for c in cells.values()]
    if FAIL in statuses:
        return FAIL
    if SKIP in statuses:
        return SKIP
    if all(s == REFUSED for s in statuses):
        return REFUSED
    if REFUSED in statuses:
        return "MIXED"
    return PASS


def columns(cells_by_engine: dict[str, dict[str, Cell]]) -> list[str]:
    seen: dict[str, None] = {}
    for row in cells_by_engine.values():
        for sub_id in row:
            seen.setdefault(sub_id.split("/", 1)[0], None)
    return list(seen)


def print_table(title: str, cells_by_engine: dict[str, dict[str, Cell]], *, verbose: bool,
                labels: dict[str, str] | None = None) -> None:
    cols = columns(cells_by_engine)
    width = max([len(c) for c in cols] + [7])
    name_width = max([len((labels or {}).get(e, e)) for e in cells_by_engine] + [8])
    print(f"\n{title}")
    print(" " * name_width + "  " + " ".join(c.ljust(width) for c in cols))
    for engine, row in cells_by_engine.items():
        words = []
        for col in cols:
            group = {k: v for k, v in row.items() if k == col or k.startswith(col + "/")}
            words.append((fold(group) if group else "-").ljust(width))
        print((labels or {}).get(engine, engine).ljust(name_width) + "  " + " ".join(words))
    print()
    for engine, row in cells_by_engine.items():
        for sub_id, cell in row.items():
            if cell.status == PASS and not verbose:
                continue
            print(f"  {(labels or {}).get(engine, engine):<9} {sub_id:<28} {cell.label()}")


def summary(cells_by_engine: dict[str, dict[str, Cell]]) -> tuple[str, int]:
    counts = {s: 0 for s in STATUSES}
    for row in cells_by_engine.values():
        for cell in row.values():
            counts[cell.status] += 1
    total = sum(counts.values())
    line = (f"{total} cells: {counts[PASS]} PASS, {counts[REFUSED]} REFUSED, "
            f"{counts[SKIP]} SKIP, {counts[FAIL]} FAIL")
    return line, 1 if counts[FAIL] else 0


def write_json(path: str, mode: str, cells_by_engine: dict[str, dict[str, Cell]]) -> int:
    """Write the table; 0, or 1 with one sentence naming the path when the
    file cannot be written (a missing folder, a read-only place)."""
    out = {
        "mode": mode,
        "engines": {
            engine: {sub_id: {"status": c.status, "detail": c.detail, "record": c.record}
                     for sub_id, c in row.items()}
            for engine, row in cells_by_engine.items()
        },
    }
    try:
        Path(path).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    except OSError as exc:
        print(f"--json: cannot write {path}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    print(f"wrote {path}")
    return 0


# --------------------------------------------------------------------------
# --image: the pre-pin check
# --------------------------------------------------------------------------


def run_image(image: str, engines: tuple[str, ...], node: str | None, origin: str) -> dict[str, dict[str, Cell]]:
    """``POST /api/engines/{engine}/verify`` for each engine: the coordinator
    asks the node's agent to run the image and holds it to this build's
    flags. A refusal is a REFUSED cell with the sentence. A coordinator that
    cannot be reached is ``access.LiveError``, as it is for ``--live``: a
    pre-pin check that checked nothing must not exit 0."""
    from urllib import error, request

    from tests.Drate_infrince_data import access

    access.sign_in(origin)
    out: dict[str, dict[str, Cell]] = {}
    for engine in engines:
        body = json.dumps({"image": image, **({"node": node} if node else {})}).encode()
        req = request.Request(f"{origin.rstrip('/')}/api/engines/{engine}/verify", data=body, method="POST",
                              headers={"content-type": "application/json", "origin": origin.rstrip("/")})
        try:
            with request.urlopen(req, timeout=900.0) as res:
                answer = json.loads(res.read().decode() or "{}")
        except error.HTTPError as exc:
            out[engine] = {"verify_image": Cell(FAIL, f"verify answered {exc.code}: {exc.read().decode(errors='replace')[:300]}")}
            continue
        except (error.URLError, OSError) as exc:
            out[engine] = {"verify_image": Cell(FAIL, f"verify did not answer: {exc}")}
            continue
        if answer.get("refusal"):
            out[engine] = {"verify_image": Cell(REFUSED, answer["refusal"])}
            continue
        verified = answer.get("verified") or {}
        detail = (f"engine_version={verified.get('engine_version')} architectures="
                  f"{verified.get('architectures')} flags_checked={verified.get('flags_checked')}")
        out[engine] = {"verify_image": Cell(PASS, detail)}
    return out


# --------------------------------------------------------------------------
# --live
# --------------------------------------------------------------------------


def run_live(origin: str, engines: tuple[str, ...], *, direct: bool, nodes: list[str],
             data_dir: Path | None, functions: bool = False, record: bool = False, model: str = "") -> tuple[dict[str, dict[str, Cell]], dict[str, str]]:
    from tests.Drate_infrince_data import access, direct_cases, function_cases, live_cases

    api_key = access.sign_in(origin)
    agents = access.agents_from(data_dir)
    if data_dir is None:
        print("  (no --data-dir / DERATE_DATA_DIR: the cells that need an agent token will SKIP)")
    table: dict[str, dict[str, Cell]] = {}
    labels: dict[str, str] = {}
    for engine in engines:
        live = live_cases.Live(origin=origin.rstrip("/"), engine=engine, api_key=api_key,
                               node_ids=list(nodes), agents=agents, data_dir=data_dir, record=record)
        print(f"\n== {engine}{' (direct)' if direct else ''}", flush=True)
        started = time.monotonic()
        runner = ((direct_cases.run_direct_functions if direct else partial(function_cases.run_functions, model=model)) if functions
                  else direct_cases.run_direct if direct else live_cases.run_live)
        if direct:
            labels[engine] = f"{engine}:direct"
        try:
            table[engine] = runner(live)
        except Exception as exc:  # a bug in the harness itself, not a verdict
            table[engine] = {"L1": Cell(FAIL, f"harness raised {type(exc).__name__}: {exc}")}
        print(f"   {engine}: {time.monotonic() - started:.0f}s", flush=True)
    return table, labels


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _engines(arg: str | None) -> tuple[str, ...]:
    if not arg:
        return ENGINES
    chosen = tuple(e.strip() for e in arg.split(",") if e.strip())
    unknown = [e for e in chosen if e not in ENGINES]
    if unknown:
        raise SystemExit(f"--engine: {', '.join(unknown)} is not one of {', '.join(ENGINES)}")
    return chosen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--engine", help="comma-separated rows (default: all of them)")
    parser.add_argument("--json", help="write the table to this file")
    parser.add_argument("--verbose", "-v", action="store_true", help="print every cell, PASS included")
    parser.add_argument("--regenerate", action="store_true",
                        help="rewrite tests/Drate_infrince_data/EXPECTED.json from the current renders")
    parser.add_argument("--image", help="verify this image through POST /api/engines/{engine}/verify on --origin (pre-pin check)")
    parser.add_argument("--node", help="--image: the node whose agent runs the probe (default: the coordinator's)")
    parser.add_argument("--live", action="store_true", help="L1-L14 against a running coordinator")
    parser.add_argument("--functions", action="store_true", help="--live: L14 alone, what each function does")
    parser.add_argument("--model", default="", metavar="WORD", help="--functions: only the models with this in their name "
                        "(ds4's do not all fit on one disk)")
    parser.add_argument("--record", action="store_true", help="--live: keep what L14 saw in engines/<name>/proofs.json")
    parser.add_argument("--origin", default=os.environ.get("DERATE_CHECK_ORIGIN", "http://localhost:8088"))
    parser.add_argument("--direct", action="store_true",
                        help="--live: start the rank through the local agent (llamacpp on a GPU estate)")
    parser.add_argument("--nodes", help="--live: two node ids for L13 (and placement of every launch)")
    parser.add_argument("--data-dir", default=os.environ.get("DERATE_DATA_DIR"),
                        help="the coordinator's data dir, for the agent token (default: $DERATE_DATA_DIR)")
    args = parser.parse_args(argv)
    if (args.functions or args.record) and args.origin.endswith(":8088"):
        parser.error("this launches one model after another: name a test coordinator with --origin, not the live one")
    if args.model and not (args.functions and not args.direct):
        parser.error("--model picks among what --functions launches, and --direct launches them all")
    engines = _engines(args.engine)
    data_dir = Path(args.data_dir).expanduser() if args.data_dir else None

    if args.regenerate:
        table, _ = run_hermetic(ENGINES)
        EXPECTED.write_text(json.dumps(records_of(table), indent=2, sort_keys=True) + "\n")
        n = sum(len(r) for r in records_of(table).values())
        print(f"wrote {EXPECTED} ({n} records over {len(ENGINES)} engines)")
        return 0

    if args.image or args.live:
        from tests.Drate_infrince_data.access import LiveError

        mode = "image" if args.image else "live"
        nodes = [n.strip() for n in (args.nodes or "").split(",") if n.strip()]
        try:
            if args.image:
                table, labels = run_image(args.image, engines, args.node, args.origin), {}
            else:
                table, labels = run_live(args.origin, engines, direct=args.direct, nodes=nodes, data_dir=data_dir,
                                         functions=args.functions, record=args.record, model=args.model)
        except LiveError as exc:
            print(f"{mode}: {exc}", file=sys.stderr)
            return 1
        title = f"image {args.image}" if args.image else f"live against {args.origin}"
        print_table(title, table, verbose=args.verbose or bool(args.image), labels=labels)
        line, code = summary(table)
        print(line)
        if args.json:
            code = write_json(args.json, mode, table) or code
        return code

    started = time.monotonic()
    table, _, found = hermetic(engines)
    print_table("hermetic: F1-F31", table, verbose=args.verbose)
    if found:
        print(found.render())
        print()
    line, code = summary(table)
    print(f"{line} ({time.monotonic() - started:.1f}s)")
    if args.json:
        code = write_json(args.json, "hermetic", table) or code
    return code


if __name__ == "__main__":
    sys.exit(main())
