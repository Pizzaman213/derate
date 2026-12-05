"""Which release each engine is pinned to: one file, current and previous.

`data_dir()/engines.json` holds, per engine, the pin that launches now and
the one before it, so a rollback is a swap and never a guess. A pin is
written only by `pinjob.PinJob` after the image has been pulled on every
matching node, probed and held to the flags the renderer emits -- this store
does the writing, atomically and private to the user, and nothing else
touches the file.

Every write re-reads under one lock before it replaces the file: two
operators pinning two engines at once must each see the other's row. A file
that cannot be parsed is no pins plus one problem sentence (`problems`); the
Engines screen shows the sentence and every engine reads as unpinned, which
is what the launcher then does -- `images.image_source` falls through to the
catalog. The next successful pin rewrites the whole file.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.core.fsutil import write_private_atomic
from backend.core.paths import data_dir

SCHEMA_VERSION = 1
#: What `engine_version_for` answers for an engine with no pin, and what a
#: launch records in its handle then.
UNPINNED = "unpinned"


@dataclass(frozen=True)
class Pin:
    """One verified release: the row id, the image it named, the digest the
    nodes hold, the version the image reported, the platform keys it was
    pulled and verified on, when, and the image id (``docker image inspect``
    ``.Id``) of the build that was verified -- so a launch can tell a node
    whose copy of the tag has since changed from one holding the proved build."""

    id: str
    image: str
    digest: str | None
    engine_version: str
    platforms: tuple[str, ...]
    verified_at: str
    image_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "image": self.image,
            "digest": self.digest,
            "engine_version": self.engine_version,
            "platforms": list(self.platforms),
            "verified_at": self.verified_at,
            "image_id": self.image_id,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "Pin":
        if not isinstance(data, dict):
            raise ValueError("a pin must be an object")
        platforms = data.get("platforms")
        if not isinstance(platforms, list) or not all(isinstance(p, str) for p in platforms):
            raise ValueError("pin.platforms must be a list of strings")
        digest, image_id = data.get("digest"), data.get("image_id")
        if digest is not None and not isinstance(digest, str):
            raise ValueError("pin.digest must be a string or null")
        if image_id is not None and not isinstance(image_id, str):
            raise ValueError("pin.image_id must be a string or null")
        return cls(
            id=_text(data, "id"),
            image=_text(data, "image"),
            digest=digest,
            engine_version=_text(data, "engine_version"),
            platforms=tuple(platforms),
            verified_at=_text(data, "verified_at"),
            image_id=image_id,
        )


def _text(data: dict, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"pin.{key} must be a non-empty string")
    return value


Pins = dict[str, tuple[Pin | None, Pin | None]]


class EnginePinStore:
    """``engine -> (current, previous)`` on disk."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else data_dir() / "engines.json"
        self._lock = threading.Lock()
        self._problems: list[str] = []

    @property
    def problems(self) -> list[str]:
        """What the last read could not make sense of; empty when the file
        parsed (or does not exist yet)."""
        return list(self._problems)

    # -- reading -------------------------------------------------------------

    def load(self) -> Pins:
        with self._lock:
            return self._read()

    def get(self, engine: str) -> tuple[Pin | None, Pin | None]:
        return self.load().get(engine, (None, None))

    def engine_version_for(self, engine: str) -> str:
        """The current pin's version, or ``"unpinned"``."""
        current, _ = self.get(engine)
        return current.engine_version if current is not None else UNPINNED

    def _read(self) -> Pins:
        self._problems = []
        try:
            text = self.path.read_text()
        except FileNotFoundError:
            return {}
        except OSError as exc:
            self._problems.append(f"{self.path}: cannot be read ({exc.strerror or exc})")
            return {}
        try:
            payload = json.loads(text)
            if not isinstance(payload, dict) or payload.get("version") != SCHEMA_VERSION:
                raise ValueError(f"expected an object with \"version\": {SCHEMA_VERSION}")
            engines = payload.get("engines")
            if not isinstance(engines, dict):
                raise ValueError('"engines" must be an object')
            out: Pins = {}
            for engine, entry in engines.items():
                if not isinstance(entry, dict):
                    raise ValueError(f"engines.{engine} must be an object")
                current = entry.get("current")
                previous = entry.get("previous")
                out[engine] = (
                    Pin.from_dict(current) if current is not None else None,
                    Pin.from_dict(previous) if previous is not None else None,
                )
            return out
        except ValueError as exc:
            self._problems.append(
                f"{self.path} could not be read ({exc}); every engine is treated as unpinned "
                f"until the next pin rewrites it"
            )
            return {}

    # -- writing -------------------------------------------------------------

    def set_current(self, engine: str, pin: Pin) -> None:
        """Make *pin* current; what was current becomes previous."""
        with self._lock:
            pins = self._read()
            current, _ = pins.get(engine, (None, None))
            pins[engine] = (pin, current)
            self._write(pins)

    def rollback(self, engine: str) -> Pin:
        """Swap current and previous; the pin that is current afterwards.
        ``LookupError`` when there is nothing to roll back to."""
        with self._lock:
            pins = self._read()
            current, previous = pins.get(engine, (None, None))
            if previous is None:
                raise LookupError(f"{engine} has no previous pin to roll back to")
            pins[engine] = (previous, current)
            self._write(pins)
            return previous

    def _write(self, pins: Pins) -> None:
        payload = {
            "version": SCHEMA_VERSION,
            "engines": {
                engine: {
                    "current": current.as_dict() if current else None,
                    "previous": previous.as_dict() if previous else None,
                }
                for engine, (current, previous) in sorted(pins.items())
            },
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_private_atomic(self.path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
        self._problems = []


__all__ = ["EnginePinStore", "Pin", "SCHEMA_VERSION", "UNPINNED"]
