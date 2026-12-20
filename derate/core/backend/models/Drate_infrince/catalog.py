"""The release catalog: which image an engine has for which platform.

One `releases.json` ships beside each engine (`engines/<name>/releases.json`)
and an operator may add rows of the same schema under
`data_dir()/engines/<name>/releases.json`; `load` reads both, shipped first,
and `select` takes the first row that matches a platform, so order inside a
file is preference. A malformed file is one problem sentence on the Engines
screen and never a raise: `GET /api/engines` has to answer with the rows it
could read, and a launch on a platform the shipped rows cover must not fail
because an operator's draft does not parse.

A row is one image for one platform set. ``arch`` of None is a multi-arch
manifest; ``cc_min``/``cc_max`` bound the CUDA compute capabilities the
build targets and are None for an accelerator that has none. The schema is
read strictly -- an unknown key, a missing one, a wrong type -- because a row
that half-parses would match a platform it did not mean to.

A row with ``"pin_only": true`` is never chosen by `select`: it is used only
once a pin job has proved it (`images.image_source` serves a verified pin
before any catalog row). Settings -> Engines -> Find versions writes rows
this way (`add_operator_row`), so a tag found in a registry is a candidate
to pin, never an image a launch picks up unproved.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from backend.core.paths import data_dir

from .command import IMAGE_REF_RE

if TYPE_CHECKING:
    from .platform import Platform

#: What a row's `platform` block may say.
ACCELS = ("cuda", "cpu")
ARCHES = ("arm64", "amd64")
OS = "linux"
ROW_KEYS = frozenset({"id", "image", "platform", "note", "pin_only"})
PLATFORM_KEYS = frozenset({"os", "arch", "accel", "cc_min", "cc_max"})
_ID_MAX = 64


@dataclass(frozen=True)
class ReleaseRow:
    id: str
    image: str
    arch: str | None
    accel: str
    cc_min: float | None
    cc_max: float | None
    note: str
    #: False for an operator's own row.
    shipped: bool = True
    os: str = OS
    #: Used only through a pin, never picked by `select` (module docstring).
    pin_only: bool = False

    def matches(self, platform: "Platform") -> bool:
        """Whether this row's image runs on *platform*. An unknown on the
        platform side (``arch`` None, ``accel`` empty, ``cc`` None -- see
        `Platform.loose`) is a wildcard; a None ``arch`` on the row side is a
        multi-arch image and matches any architecture. A ``cpu`` row needs no
        accelerator and so runs on a machine that has one too (the CPU
        llama.cpp build on a Spark -- `flags.placement_refusal` is what keeps
        it off GPU nodes, and for an accounting reason, not this one); a
        ``cuda`` row needs CUDA within its compute-capability range."""
        if platform.os != self.os:
            return False
        if self.arch is not None and platform.arch is not None and self.arch != platform.arch:
            return False
        if self.accel == "cpu":
            return True
        if platform.accel and self.accel != platform.accel:
            return False
        if platform.cc is not None:
            if self.cc_min is not None and platform.cc < self.cc_min:
                return False
            if self.cc_max is not None and platform.cc > self.cc_max:
                return False
        return True

    def as_dict(self) -> dict[str, Any]:
        """The contract's row shape, without ``present_on`` (the API adds it)."""
        return {
            "id": self.id,
            "image": self.image,
            "platform": {
                "os": self.os,
                "arch": self.arch,
                "accel": self.accel,
                "cc_min": self.cc_min,
                "cc_max": self.cc_max,
            },
            "note": self.note,
            "pin_only": self.pin_only,
            "shipped": self.shipped,
        }


def shipped_path(engine: str) -> Path:
    return Path(__file__).resolve().parent / "engines" / engine / "releases.json"


def operator_path(engine: str, root: Path | None = None) -> Path:
    return (root or data_dir()) / "engines" / engine / "releases.json"


def load(engine: str, *, root: Path | None = None) -> tuple[list[ReleaseRow], list[str]]:
    """``(rows, problems)``: the shipped rows then the operator's, in file
    order; one problem sentence per file that could not be read, naming the
    file and the first thing wrong with it."""
    rows: list[ReleaseRow] = []
    problems: list[str] = []
    for path, shipped in ((shipped_path(engine), True), (operator_path(engine, root), False)):
        if not shipped and not path.is_file():
            continue
        found, problem = _read(path, engine, shipped=shipped)
        rows.extend(found)
        if problem:
            problems.append(problem)
    seen: set[str] = set()
    for row in rows:
        if row.id in seen:
            problems.append(f"{engine}: release row id {row.id!r} appears more than once")
        seen.add(row.id)
    return rows, problems


def select(engine: str, platform: "Platform", *, rows: list[ReleaseRow] | None = None) -> ReleaseRow | None:
    """The first row of *engine* that matches *platform*, or None. A
    ``pin_only`` row is skipped: it reaches a launch only as a pin."""
    if rows is None:
        rows, _ = load(engine)
    return next((row for row in rows if not row.pin_only and row.matches(platform)), None)


def row(engine: str, row_id: str, *, rows: list[ReleaseRow] | None = None) -> ReleaseRow | None:
    if rows is None:
        rows, _ = load(engine)
    return next((r for r in rows if r.id == row_id), None)


# -- parsing --------------------------------------------------------------------


def _read(path: Path, engine: str, *, shipped: bool) -> tuple[list[ReleaseRow], str | None]:
    try:
        payload = json.loads(path.read_text())
    except OSError as exc:
        return [], f"{path}: cannot be read ({exc.strerror or exc})"
    except ValueError as exc:
        return [], f"{path}: not JSON ({exc})"
    try:
        return parse(payload, engine, shipped=shipped), None
    except ValueError as exc:
        return [], f"{path}: {exc}"


def parse(payload: Any, engine: str, *, shipped: bool = True) -> list[ReleaseRow]:
    """Rows out of one file's JSON. ``ValueError`` names the first fault; a
    file with one bad row contributes nothing, so a half-read catalog can
    never match a platform its author did not mean."""
    if not isinstance(payload, dict):
        raise ValueError("the top level must be an object")
    if payload.get("engine") != engine:
        raise ValueError(f"\"engine\" must be {engine!r}, not {payload.get('engine')!r}")
    raw_rows = payload.get("rows")
    if not isinstance(raw_rows, list):
        raise ValueError('"rows" must be a list')
    rows: list[ReleaseRow] = []
    for index, raw in enumerate(raw_rows):
        try:
            rows.append(_parse_row(raw, shipped=shipped))
        except ValueError as exc:
            raise ValueError(f"rows[{index}]: {exc}") from None
    return rows


def _parse_row(raw: Any, *, shipped: bool) -> ReleaseRow:
    if not isinstance(raw, dict):
        raise ValueError("must be an object")
    unknown = set(raw) - ROW_KEYS
    if unknown:
        raise ValueError(f"unknown key {sorted(unknown)[0]!r}")
    row_id = raw.get("id")
    if not isinstance(row_id, str) or not row_id or len(row_id) > _ID_MAX or "/" in row_id or not row_id.isprintable():
        raise ValueError('"id" must be a short printable string with no "/"')
    image = raw.get("image")
    if not isinstance(image, str) or not IMAGE_REF_RE.match(image):
        raise ValueError(f'"image" {image!r} is not a docker image reference')
    note = raw.get("note", "")
    if not isinstance(note, str):
        raise ValueError('"note" must be a string')
    pin_only = raw.get("pin_only", False)
    if not isinstance(pin_only, bool):
        raise ValueError('"pin_only" must be true or false')
    plat = raw.get("platform")
    if not isinstance(plat, dict):
        raise ValueError('"platform" must be an object')
    unknown = set(plat) - PLATFORM_KEYS
    if unknown:
        raise ValueError(f"platform: unknown key {sorted(unknown)[0]!r}")
    if plat.get("os", OS) != OS:
        raise ValueError(f'platform.os must be "{OS}"')
    arch = plat.get("arch")
    if arch is not None and arch not in ARCHES:
        raise ValueError(f"platform.arch must be one of {', '.join(ARCHES)} or null")
    accel = plat.get("accel")
    if accel not in ACCELS:
        raise ValueError(f"platform.accel must be one of {', '.join(ACCELS)}")
    cc_min, cc_max = _cc(plat.get("cc_min"), "cc_min"), _cc(plat.get("cc_max"), "cc_max")
    if accel == "cpu" and (cc_min is not None or cc_max is not None):
        raise ValueError("platform.cc_min/cc_max must be null for accel cpu")
    if cc_min is not None and cc_max is not None and cc_min > cc_max:
        raise ValueError("platform.cc_min is above cc_max")
    return ReleaseRow(
        id=row_id, image=image, arch=arch, accel=accel,
        cc_min=cc_min, cc_max=cc_max, note=note, shipped=shipped, pin_only=pin_only,
    )


def _cc(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"platform.{name} must be a positive number or null")
    return float(value)


# -- the operator's file ---------------------------------------------------------


def add_operator_row(engine: str, raw: dict[str, Any], *, root: Path | None = None) -> ReleaseRow:
    """Append one row to the operator's file and return it as read back.

    ``ValueError`` (the sentence is the refusal) for a row that does not
    parse, an id or image the engine already has (shipped or operator), or
    an operator file that cannot be read -- it is never rewritten over a
    draft that does not parse. Other top-level keys in the file are kept."""
    path = operator_path(engine, root)
    payload: dict[str, Any] = {"engine": engine, "rows": []}
    if path.is_file():
        try:
            payload = json.loads(path.read_text())
            parse(payload, engine, shipped=False)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{path} cannot be added to: {exc}") from None
    new = _parse_row(raw, shipped=False)
    existing, _ = load(engine, root=root)
    for r in existing:
        if r.id == new.id:
            raise ValueError(f"{engine} already has a release row with id {new.id!r}")
        if r.image == new.image and r.arch == new.arch and r.accel == new.accel:
            raise ValueError(f"{engine} already has {new.image} for that platform, as {r.id!r}")
    payload["rows"] = [*payload.get("rows", []), raw]
    _write(path, payload)
    return new


def remove_operator_row(engine: str, row_id: str, *, root: Path | None = None) -> None:
    """Drop one of the operator's rows. ``LookupError`` when the operator's
    file has no such row (a shipped row cannot be removed here)."""
    path = operator_path(engine, root)
    if not path.is_file():
        raise LookupError(f"{engine} has no release row {row_id!r} of your own")
    try:
        payload = json.loads(path.read_text())
        parse(payload, engine, shipped=False)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} cannot be changed: {exc}") from None
    kept = [r for r in payload["rows"] if r.get("id") != row_id]
    if len(kept) == len(payload["rows"]):
        raise LookupError(f"{engine} has no release row {row_id!r} of your own")
    payload["rows"] = kept
    _write(path, payload)


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    os.replace(tmp, path)


__all__ = [
    "ReleaseRow", "add_operator_row", "load", "operator_path", "parse", "remove_operator_row",
    "row", "select", "shipped_path",
]
