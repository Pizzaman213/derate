"""Where app definitions live, and how the two catalogs merge.

Built-in definitions ship in the repo as `derate/apps/<id>/app.yaml`, beside
`derate/core/`; the operator's own live under ``data_dir()/apps/<id>/`` and
survive upgrades. A custom definition with a built-in's id replaces it and is
marked ``overrides``. One bad folder is reported and skipped -- it never hides
the others.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from backend.core.paths import data_dir

from .media import AppMedia, scan
from .spec import AppSpec, SpecError, parse_text


def builtin_root() -> Path:
    """`derate/apps/`. The image keeps the repo's depth, so this resolves the
    same in a checkout and in the container."""
    override = os.environ.get("DERATE_APPS_DIR", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[4] / "apps"


def custom_root() -> Path:
    return data_dir() / "apps"


@dataclass(frozen=True)
class CatalogProblem:
    source: str
    folder: str
    problem: str


@dataclass(frozen=True)
class Catalog:
    specs: dict[str, AppSpec]
    problems: tuple[CatalogProblem, ...] = ()
    #: app id -> its pictures and pages, read from the folder it came from.
    media: dict[str, AppMedia] = field(default_factory=dict)
    #: app id -> the folder its definition was read from.
    folders: dict[str, Path] = field(default_factory=dict)


def _read_folder(root: Path, source: str) -> tuple[dict[str, AppSpec], list[CatalogProblem], dict[str, Path]]:
    specs: dict[str, AppSpec] = {}
    problems: list[CatalogProblem] = []
    folders_by_id: dict[str, Path] = {}
    try:
        folders = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
    except FileNotFoundError:
        return specs, problems, folders_by_id
    except OSError as exc:
        return specs, [CatalogProblem(source, str(root), f"could not be read: {exc}")], folders_by_id
    for folder in folders:
        manifest = folder / "app.yaml"
        if not manifest.is_file():
            problems.append(CatalogProblem(source, folder.name, "has no app.yaml."))
            continue
        try:
            specs[folder.name] = parse_text(manifest.read_text(encoding="utf-8"), folder=folder, source=source)
            folders_by_id[folder.name] = folder
        except SpecError as exc:
            problems += [CatalogProblem(source, folder.name, p) for p in exc.problems]
        except (OSError, UnicodeDecodeError) as exc:
            problems.append(CatalogProblem(source, folder.name, f"app.yaml could not be read: {exc}"))
    return specs, problems, folders_by_id


def load_catalog(builtin: Path | None = None, custom: Path | None = None) -> Catalog:
    """Both catalogs merged. Two apps on one port cannot both run, so the later
    one by id is dropped with a sentence naming the first."""
    builtins, problems, folders = _read_folder(builtin or builtin_root(), "builtin")
    customs, more, custom_folders = _read_folder(custom or custom_root(), "custom")
    problems += more
    folders.update(custom_folders)
    merged = dict(builtins)
    for app_id, spec in customs.items():
        merged[app_id] = replace(spec, overrides=app_id in builtins)
    by_port: dict[int, str] = {}
    for app_id in sorted(merged):
        spec = merged[app_id]
        first = by_port.setdefault(spec.ui_port, app_id)
        if first != app_id:
            problems.append(
                CatalogProblem(spec.source, app_id, f"uses port {spec.ui_port}, which {first} already uses.")
            )
            del merged[app_id]
    media: dict[str, AppMedia] = {}
    for app_id, spec in merged.items():
        media[app_id] = scan(folders.get(app_id), spec.screenshot_captions)
        problems += [CatalogProblem(spec.source, app_id, p) for p in media[app_id].problems]
    return Catalog(
        specs=merged, problems=tuple(problems), media=media,
        folders={i: folders[i] for i in merged if i in folders},
    )
