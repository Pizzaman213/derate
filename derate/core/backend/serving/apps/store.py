"""`apps.json`: what is installed, and the custom definitions on disk.

The record is everything derate needs to manage an app it started and nothing
it would have to protect: which model, which key id, who installed it. The
key's secret and the dashboard password are never written here -- they exist
in memory for the length of one request and in the app's own volume, and
nowhere else. Same file discipline as ``gateway/profiles_store.py``: one lock,
an atomic 0600 write, a version envelope. A file that is there and cannot be
read is refused, never taken as empty: every app would read as another derate's,
and the next write would lose the records for good.
"""

from __future__ import annotations

import json
import shutil
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from backend.core import fsutil
from backend.core.paths import data_dir

from .catalog import custom_root as default_custom_root
from .errors import AppError

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class AppRecord:
    app_id: str
    model: str
    key_id: str
    installed_at: float
    installed_by: str
    login_user: str | None = None
    #: Whether its container was made with a stamp. Kept beside the rows in the
    #: file, not in them: an older derate refuses or drops a row with a new field.
    stamped: bool = False


def apps_path(root: Path | None = None) -> Path:
    return (root or data_dir()) / "apps.json"


class AppStore:
    def __init__(self, path: Path | None = None, custom_root: Path | None = None) -> None:
        self._path = path
        self._custom_root = custom_root
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path or apps_path()

    @property
    def custom_root(self) -> Path:
        return self._custom_root or default_custom_root()

    def _load(self) -> dict[str, AppRecord]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:  # ValueError: not JSON, or not UTF-8
            raise self._unreadable(str(exc)) from None
        if not isinstance(raw, dict) or raw.get("version") != SCHEMA_VERSION:
            raise self._unreadable(f"it is not version {SCHEMA_VERSION} of the format")
        try:
            stamped = set(raw.get("stamped") or [])
            return {row["app_id"]: AppRecord(**row, stamped=row["app_id"] in stamped)
                    for row in raw.get("installed") or []}
        except (TypeError, KeyError):
            raise self._unreadable("it has an entry this version does not know") from None

    def _unreadable(self, why: str) -> AppError:
        return AppError(
            "records_unreadable",
            f"derate cannot read which apps it installed: {self.path}: {why}. No app can be changed until that "
            "file is repaired, or moved away if it is lost.",
            503,
        )

    def _save(self, records: dict[str, AppRecord]) -> None:
        rows = [asdict(r) for _, r in sorted(records.items())]
        body = {
            "version": SCHEMA_VERSION,
            "stamped": [row["app_id"] for row in rows if row.pop("stamped")],
            "installed": rows,
        }
        fsutil.write_private_atomic(self.path, json.dumps(body, indent=2, sort_keys=True))

    def all(self) -> dict[str, AppRecord]:
        with self._lock:
            return self._load()

    def get(self, app_id: str) -> AppRecord | None:
        return self.all().get(app_id)

    def put(self, record: AppRecord) -> None:
        with self._lock:
            records = self._load()
            records[record.app_id] = record
            self._save(records)

    def delete(self, app_id: str) -> None:
        with self._lock:
            records = self._load()
            if records.pop(app_id, None) is not None:
                self._save(records)

    # -- custom definitions ---------------------------------------------------

    def definition_path(self, app_id: str) -> Path:
        return self.custom_root / app_id / "app.yaml"

    def write_definition(self, app_id: str, text: str) -> Path:
        path = self.definition_path(app_id)
        with self._lock:
            fsutil.write_private_atomic(path, text)
        return path

    def write_bytes(self, path: Path, data: bytes) -> None:
        """An uploaded picture, written as one rename inside the custom root.

        Through ``fsutil.write_private_atomic``: its temporary file is created
        fresh by mkstemp, so a symlink planted where a fixed temp name would be
        is never followed."""
        root = self.custom_root.resolve()
        if not path.resolve().is_relative_to(root) or path.is_symlink():
            raise ValueError(f"{path} is outside {root}")
        with self._lock:
            fsutil.write_private_atomic(path, data)

    def delete_definition(self, app_id: str) -> bool:
        folder = self.custom_root / app_id
        with self._lock:
            if not folder.is_dir():
                return False
            shutil.rmtree(folder)
            return True
