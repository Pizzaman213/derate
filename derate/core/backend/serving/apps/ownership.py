"""Whose app is this? Containers are named by app, so every derate on a machine
sees every app container on it. One is ours when this derate's apps.json has a
record for the app AND the container carries that record's stamp; anything else
may be shown and nothing more. The stamp is needed because a record can outlive
its container: another derate may have installed the same app since.
"""

from __future__ import annotations

from .docker import AppState
from .errors import AppError
from .spec import AppSpec
from .store import AppRecord


def stamp(record: AppRecord) -> str:
    """This install, and no other: a new key or model keeps it."""
    return repr(record.installed_at)


def made_by(record: AppRecord, state: AppState | None) -> bool:
    """Whether this very install created the container."""
    return state is not None and state.stamp == stamp(record)


def is_ours(record: AppRecord | None, state: AppState | None) -> bool:
    # A container from before stamps has none. Only a record from then may claim
    # it: an install that stamps its own never left one without.
    return record is not None and (
        state is None or made_by(record, state) or not (state.stamp or record.stamped))


def foreign_reason(spec: AppSpec, stale: bool = False) -> str:
    """*stale*: this derate installed the app once, and that container is gone."""
    if stale:
        return (
            f"Installed by another derate on this machine, in place of the {spec.title} this one installed. "
            "Clear the old record to delete its key here; the app that is running is left alone."
        )
    return (
        "Installed by another derate on this machine. Manage it from the derate that installed it. "
        f"If that one is gone, remove the container {spec.container} with docker, then install it here."
    )


def require_ours(record: AppRecord | None, spec: AppSpec, states: dict[str, AppState], doing: str) -> None:
    """Refuse *doing* unless this derate installed the app."""
    if is_ours(record, states.get(spec.id)):
        return
    if spec.id in states:
        raise AppError("not_ours", foreign_reason(spec, record is not None), 409)
    raise AppError("not_installed", f"{spec.title} is not installed, so there is nothing to {doing}.", 409)


def orphan_spec(app_id: str) -> AppSpec:
    """An app whose definition is gone: enough to name its container and volume.
    ``data`` is set so Remove with "also delete data" removes the volume."""
    return AppSpec(id=app_id, title=app_id, image="", ui_port=0, data="/", source="orphan")


def orphan_reason(app_id: str, problems) -> str:
    said = [p.problem for p in problems if p.folder == app_id]
    why = f" It says: {said[0]}" if said else " Its definition is gone."
    return (
        f"{app_id} is installed but its definition no longer loads, so it can only be stopped, "
        f"started or removed.{why}"
    )
