"""Persisted roster: which nodes are members or candidates, across a restart.

Registry.__init__ used to start every process with an empty ``_members`` and
``_candidates`` dict, so a coordinator restart forgot every admitted worker --
the roster only ever lived in memory. This is the durable half: profiles and
agent URLs survive, live telemetry does not (it means nothing minutes later,
and the health/telemetry loops repopulate it within one round anyway).

Written on every membership change through ``fsutil.write_private_atomic``
(tempfile, fsync, rename), so a crash mid-write never leaves a half-written
``registry.json`` for the next start to trip over.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from backend.core import fsutil, jsonstore

log = logging.getLogger(__name__)

ROSTER_FILE = "registry.json"


def _empty() -> dict:
    return {"members": {}, "candidates": {}}


def load_roster(data_dir: Path) -> dict:
    """Read the persisted roster. Absent: start empty. Unusable: the file is
    kept as ``registry.json.corrupt-<ts>`` (``core/jsonstore.py``) and the
    roster starts empty, so the next membership change cannot overwrite the
    only record of who the members were."""
    path = Path(data_dir) / ROSTER_FILE
    raw = jsonstore.load_object(path)
    if raw is None:
        return _empty()
    members = raw.get("members")
    candidates = raw.get("candidates")
    return {
        "members": members if isinstance(members, dict) else {},
        "candidates": candidates if isinstance(candidates, dict) else {},
    }


def save_roster(data_dir: Path, members: dict, candidates: dict) -> None:
    """Atomically overwrite the roster file. Best-effort: a failure only warns.

    An unwritable data volume should not take the process down -- the roster
    just does not survive the next restart, same tradeoff identity.py makes
    for the cluster token.
    """
    path = Path(data_dir) / ROSTER_FILE
    payload = {"members": members, "candidates": candidates}
    try:
        fsutil.write_private_atomic(path, json.dumps(payload))
    except OSError as exc:
        log.warning(
            "could not persist registry roster to %s (%s); it will not survive "
            "a restart",
            path,
            exc,
        )
