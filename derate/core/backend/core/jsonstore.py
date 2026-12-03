"""Reading a JSON state file without ever destroying the only copy of it.

Nine stores under ``data_dir()`` used to share one quiet failure: a file they
could not parse, or one in a shape they did not expect, was logged and read as
*empty* -- and the next ordinary save then wrote that empty state over it. One
bad byte, or a downgrade past a format change, and every provider, route limit,
sign-in or roster entry was gone, with a warning in the log as the only trace.

This module is the one rule they all follow now:

* **missing** -- ``None``; the store starts from its own default.
* **unreadable, not JSON, not UTF-8, or not an object** -- the file is renamed
  to ``<name>.corrupt-<UTC timestamp>``, an ERROR names the new path, and the
  caller gets ``None``. The next save writes a fresh file beside the preserved
  one instead of over it.
* **written by a newer build** (its version field is an int above what this
  build reads) -- :class:`StoreTooNew`. Nothing is renamed and nothing is
  written: reading it as empty is exactly the overwrite this exists to stop,
  and the file is not damaged, just not ours to read. The same posture
  ``access/keys/store.py`` and ``access/auth/store.py`` take for their SQLite
  schema version.

A store that validates deeper than "is it an object" -- a policy enum, a
nested shape -- calls :func:`quarantine` itself when that fails, so a file the
store cannot use is moved aside by the same rule rather than overwritten.

Messages never quote the file: several of these files hold nothing but
secrets, and a JSON error is reported by position, not by content.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CORRUPT_SUFFIX = ".corrupt-"


class CorruptStore(ValueError):
    """The file exists and cannot be used as this store's state."""


class StoreTooNew(RuntimeError):
    """The file was written by a newer derate than this one.

    Raised rather than degraded to empty: the next save would overwrite a file
    that is perfectly good, just not readable by this build.
    """


def quarantine(path: Path | str, reason: str) -> Path | None:
    """Rename *path* to ``<name>.corrupt-<UTC timestamp>`` and log an ERROR.

    The caller says what happens next (an empty store, a refusal to start).

    Returns the new path, or None when there was nothing to move (another
    reader got there first) or the rename failed -- the latter logged too,
    because a file that could not be preserved is about to be overwritten.
    """
    path = Path(path)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = path.with_name(f"{path.name}{CORRUPT_SUFFIX}{stamp}")
    n = 1
    while target.exists():
        target = path.with_name(f"{path.name}{CORRUPT_SUFFIX}{stamp}-{n}")
        n += 1
    try:
        os.rename(path, target)
    except FileNotFoundError:
        return None
    except OSError as exc:
        log.error(
            "%s is unusable (%s) and could not be moved aside (%s); it will be "
            "overwritten by the next save",
            path, reason, type(exc).__name__,
        )
        return None
    log.error("%s is unusable (%s); moved aside to %s", path, reason, target)
    return target


def _version_check(raw: dict, path: Path, version_key: str, newest: int | None) -> None:
    if newest is None or version_key not in raw:
        return
    version = raw[version_key]
    if isinstance(version, bool) or not isinstance(version, int):
        raise CorruptStore(f"its {version_key!r} is {type(version).__name__}, not a number")
    if version > newest:
        raise StoreTooNew(
            f"{path} is format version {version}, written by a newer derate; this "
            f"build reads up to version {newest}. Refusing to read it as empty, "
            "because the next save would overwrite it. Run the newer build, or "
            "move the file aside to start this store over."
        )


def read_object(
    path: Path | str,
    *,
    newest: int | None = None,
    version_key: str = "version",
    allow_list: bool = False,
) -> Any:
    """The file's top-level object, or None when it does not exist.

    Raises :class:`CorruptStore` for a file that is not a UTF-8 JSON object
    (or whose version field is not a number), ``OSError`` for one that cannot
    be read, and :class:`StoreTooNew` for one above *newest*. A file that is
    empty or only whitespace is an empty object, as the stores have always
    read it. *allow_list* accepts a top-level array as well, for a store whose
    first format was one. For a caller that must decide for itself what a bad
    file means -- :func:`load_object` is the usual entry point.
    """
    path = Path(path)
    try:
        data = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        # NotADirectoryError: a parent is a file, so this file cannot exist.
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CorruptStore(f"not UTF-8 at byte {exc.start}") from None
    if not text.strip():
        return {}
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CorruptStore(f"not valid JSON at line {exc.lineno} column {exc.colno}") from None
    except (ValueError, RecursionError):  # an over-long integer; absurd nesting
        raise CorruptStore("not parseable as JSON") from None
    if allow_list and isinstance(raw, list):
        return raw
    if not isinstance(raw, dict):
        raise CorruptStore(f"the top level is a JSON {type(raw).__name__}, not an object")
    _version_check(raw, path, version_key, newest)
    return raw


def load_object(
    path: Path | str,
    *,
    newest: int | None = None,
    version_key: str = "version",
    allow_list: bool = False,
) -> Any:
    """:func:`read_object`, with a bad file moved aside and read as absent.

    None means "start from the default": the file did not exist, or it was
    unusable and is now preserved as ``<name>.corrupt-<ts>``. Still raises
    :class:`StoreTooNew`.
    """
    try:
        return read_object(
            path, newest=newest, version_key=version_key, allow_list=allow_list
        )
    except CorruptStore as exc:
        quarantine(path, str(exc))
    except OSError as exc:
        quarantine(path, f"unreadable: {type(exc).__name__}")
    return None
