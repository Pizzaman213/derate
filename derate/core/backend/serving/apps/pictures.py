"""Serving an app's pictures and pages, and changing a custom app's.

Separate from ``manager.py`` because none of it runs a container. The rules
that decide whether a picture is usable live in ``media.py``; this applies them
to one app: serve the bytes the catalog found, read its README and the
changelog section for its tested version, and -- for a custom app only --
add, remove, caption and order its screenshots and set its icon. A built-in
app's pictures change in `derate/apps/<id>/`, through a PR, never here.

**A screenshot is addressed by its FILE NAME, never by its position.** A
position is only true of one moment of a list that edits keep moving; the
first version addressed slots by index and the breaker had it delete the
wrong file and overwrite another. Every change here rewrites the manifest's
`screenshots:` list in full, so the order on disk is always explicit, and runs
under one lock with everything that can refuse it asked first -- a refusal
leaves the folder exactly as it was.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from . import media as mediamod
from .catalog import Catalog
from .definitions import Definitions
from .errors import AppError
from .spec import MAX_SCREENSHOTS, AppSpec, caption_problem
from .store import AppStore

_NUMBERED = re.compile(r"^(\d+)\.")


class Pictures:
    def __init__(
        self,
        *,
        catalog: Callable[[], Catalog],
        one: Callable[[str], dict],
        reload: Callable[[], object],
        store: AppStore,
        definitions: Definitions,
    ) -> None:
        self._catalog = catalog
        self._one = one
        self._reload = reload
        self._store = store
        self._definitions = definitions
        self._lock = definitions.lock

    # -- reading -------------------------------------------------------------------

    def _spec(self, app_id: str) -> AppSpec:
        spec = self._catalog().specs.get(app_id)
        if spec is None:
            raise AppError("unknown_app", f"There is no app called {app_id!r} in the catalog.", 404)
        return spec

    def _media(self, app_id: str) -> mediamod.AppMedia:
        return self._catalog().media.get(app_id) or mediamod.AppMedia()

    def payload(self, app_id: str) -> dict:
        m = self._media(app_id)
        return {
            # The content hash is in the URL, so a new file is a new URL and
            # the long cache on the route is never stale.
            "icon_url": f"/api/apps/{app_id}/icon?v={m.icon.sha}" if m.icon else None,
            "screenshots": [
                {
                    "file": img.name,
                    "url": f"/api/apps/{app_id}/screenshots/{img.name}?v={img.sha}",
                    "caption": caption or None,
                    **img.payload_dims(),
                }
                for img, caption in m.screenshots
            ],
            "has_readme": m.readme is not None,
            "has_changelog": m.changelog is not None,
        }

    def image(self, app_id: str, which: str, file: str = "") -> tuple[bytes, str, str]:
        """The bytes, type and content hash of an app's icon or of the
        screenshot named *file*."""
        spec = self._spec(app_id)
        m = self._media(spec.id)
        if which == "icon":
            img = m.icon
        else:
            img = next((i for i, _c in m.screenshots if i.name == file), None)
        if img is None:
            raise AppError("no_media", f"{spec.title} has no such picture.", 404)
        try:
            data = img.path.read_bytes()
        except OSError:
            raise AppError("no_media", f"{spec.title}'s picture could not be read; reload the catalog.", 404) from None
        return data, img.mime, img.sha

    def about(self, app_id: str) -> dict:
        spec = self._spec(app_id)
        m = self._media(spec.id)
        return {
            "readme": mediamod.read_text(m.readme),
            "changelog": mediamod.changelog_section(mediamod.read_text(m.changelog), spec.version_tested),
        }

    # -- changing a custom app's -----------------------------------------------------

    def _custom_folder(self, app_id: str) -> tuple[AppSpec, Path]:
        spec = self._spec(app_id)
        if spec.source != "custom":
            raise AppError(
                "builtin_read_only",
                f"{spec.title} ships with derate; its pictures change in derate/apps/{app_id}/, not here.",
                409,
            )
        return spec, self._store.custom_root / app_id

    def _current(self, app_id: str) -> list[tuple[str, str]]:
        """The list as it is on disk NOW: called under the lock, after a reload,
        so a change never rewrites the manifest from a stale read."""
        self._reload()
        return [(img.name, caption) for img, caption in self._media(app_id).screenshots]

    def _write(self, path: Path, data: bytes) -> None:
        try:
            self._store.write_bytes(path, data)
        except (ValueError, OSError) as exc:
            raise AppError("media_refused", f"The picture could not be written: {exc}") from None

    def _done(self, app_id: str) -> dict:
        # The reload happened under the lock, with the write it follows.
        return {"ok": True, "app": self._one(app_id)}

    def put_icon(self, app_id: str, data: bytes, *, name: str) -> dict:
        _spec, folder = self._custom_folder(app_id)
        try:
            mime, _w, _h = mediamod.check_icon(data, name=name)
        except mediamod.MediaError as exc:
            raise AppError("media_refused", str(exc)) from None
        target = folder / f"icon{mediamod.EXTENSIONS[mime][0]}"
        with self._lock:
            # The new icon first, then the old ones of another kind: a failed
            # write leaves the old icon, never none.
            self._write(target, data)
            for old in folder.glob("icon.*"):
                if old.name != target.name and (old.is_file() or old.is_symlink()):
                    old.unlink(missing_ok=True)
            self._reload()
        return self._done(app_id)

    def delete_icon(self, app_id: str) -> dict:
        _spec, folder = self._custom_folder(app_id)
        with self._lock:
            for old in folder.glob("icon.*"):
                if old.is_file() or old.is_symlink():
                    old.unlink(missing_ok=True)
            self._reload()
        return self._done(app_id)

    def add_screenshot(self, app_id: str, data: bytes, *, name: str, caption: str | None) -> dict:
        """Append a screenshot under a fresh name; nothing existing is touched."""
        spec, folder = self._custom_folder(app_id)
        problem = caption_problem(caption or "")
        if problem:
            raise AppError("media_refused", problem)
        try:
            mime, _w, _h = mediamod.check_screenshot(data, name=name)
        except mediamod.MediaError as exc:
            raise AppError("media_refused", str(exc)) from None
        with self._lock:
            entries = self._current(app_id)
            if len(entries) >= MAX_SCREENSHOTS:
                raise AppError(
                    "media_refused", f"{spec.title} already has {MAX_SCREENSHOTS} screenshots; remove one first."
                )
            shot_dir = folder / "screenshots"
            try:
                taken = {p.name for p in shot_dir.iterdir()} if shot_dir.is_dir() else set()
            except OSError as exc:
                raise AppError("media_refused", f"screenshots/ could not be read: {exc}") from None
            numbers = [int(m.group(1)) for n in taken if (m := _NUMBERED.match(n))]
            filename = f"{max(numbers, default=0) + 1:02d}{mediamod.EXTENSIONS[mime][0]}"
            if filename in taken:  # cannot happen by construction; never overwrite if it does
                raise AppError("media_refused", f"screenshots/{filename} already exists; reload the catalog.")
            self._write(shot_dir / filename, data)
            try:
                self._definitions.set_screenshots(app_id, [*entries, (filename, (caption or "").strip())])
            except Exception:
                (shot_dir / filename).unlink(missing_ok=True)
                raise
            self._reload()
        # The new file's name, so a caller never has to guess it from order.
        return {**self._done(app_id), "file": filename}

    def caption_screenshot(self, app_id: str, file: str, caption: object) -> dict:
        self._custom_folder(app_id)
        problem = caption_problem(caption) if isinstance(caption, str) else "A caption must be text."
        if problem:
            raise AppError("media_refused", problem)
        with self._lock:
            entries = self._current(app_id)
            if file not in {f for f, _c in entries}:
                raise AppError("no_media", f"There is no screenshot named {file!r}.", 404)
            self._definitions.set_screenshots(
                app_id, [(f, caption.strip() if f == file else c) for f, c in entries]  # type: ignore[union-attr]
            )
            self._reload()
        return self._done(app_id)

    def order_screenshots(self, app_id: str, files: object) -> dict:
        self._custom_folder(app_id)
        with self._lock:
            entries = self._current(app_id)
            names = [f for f, _c in entries]
            if (
                not isinstance(files, list)
                or not all(isinstance(f, str) for f in files)
                or sorted(files) != sorted(names)
            ):
                raise AppError(
                    "media_refused", "Send every current screenshot's file name exactly once, in the new order."
                )
            captions = dict(entries)
            self._definitions.set_screenshots(app_id, [(f, captions[f]) for f in files])
            self._reload()
        return self._done(app_id)

    def delete_screenshot(self, app_id: str, file: str) -> dict:
        _spec, folder = self._custom_folder(app_id)
        with self._lock:
            entries = self._current(app_id)
            if file not in {f for f, _c in entries}:
                raise AppError("no_media", f"There is no screenshot named {file!r}.", 404)
            self._definitions.set_screenshots(app_id, [(f, c) for f, c in entries if f != file])
            (folder / "screenshots" / file).unlink(missing_ok=True)
            self._reload()
        return self._done(app_id)
