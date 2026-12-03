"""`apps.json`: what is installed, and the custom definitions on disk.

The record is everything derate needs to manage an app it started and nothing
it would have to protect: which model, which key id, who installed it. The
key's secret and the dashboard password are never written here -- they exist
in memory for the length of one request and in the app's own volume, and
nowhere else. Same file discipline as ``gateway/profiles_store.py``: one lock,
an atomic 0600 write, a version envelope, a corrupt file moved aside and
read as empty (``core/jsonstore.py``).
"""

from __future__ import annotations

import json
import logging
import shutil
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from backend.core import fsutil, jsonstore
from backend.core.paths import data_dir

from .catalog import custom_root as default_custom_root

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class AppRecord:
    app_id: str
    model: str
    key_id: str
    installed_at: float
    installed_by: str
    login_user: str | None = None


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
        # Unusable: kept as apps.json.corrupt-<ts>, read as empty -- so the next
        # install cannot erase the record of what is running. From a newer
        # build: StoreTooNew, rather than empty and then overwritten.
        raw = jsonstore.load_object(self.path, newest=SCHEMA_VERSION)
        if raw is None:
            return {}
        rows = raw.get("installed") or []
        out: dict[str, AppRecord] = {}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            try:
                rec = AppRecord(**row)
            except TypeError:
                continue
            out[rec.app_id] = rec
        return out

    def _save(self, records: dict[str, AppRecord]) -> None:
        body = {
            "version": SCHEMA_VERSION,
            "installed": [asdict(r) for _, r in sorted(records.items())],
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
