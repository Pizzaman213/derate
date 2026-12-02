"""Custom app definitions: validate, import, read, save, delete.

Everything the Add app form does. Separate from ``manager.py`` because none
of it runs a container: it reads and writes definitions and asks the
registry whether an image exists. A draft from the form becomes YAML through
``draft.py`` and is judged by the same parser a hand-written file meets, so
the form cannot save anything a file could not.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

import yaml

from . import draft as draftmod
from .catalog import Catalog, builtin_root
from .docker import Docker
from .errors import AppError
from .importer import ImportRefused, registry_refusal
from .spec import AppSpec, SpecError, parse_text
from .store import AppStore


def image_findings(
    spec: AppSpec, *, docker: Docker, here: str | None,
    registry_check: Callable[[str], str | None], built_in: bool = False,
) -> tuple[list[str], list[str]]:
    """``(problems, notes)`` from asking the registry about *spec*'s image.

    The one check behind both the Add app form and `check --image`, so the two
    cannot disagree. *built_in* adds what a shipped app must also satisfy: its
    image runs on arm64, and `arch` claims nothing the registry does not list.
    A registry derate will not contact is a note for the form (an operator's
    LAN registry is legitimate) and a problem for a built-in (which must pull
    from a public one).
    """
    why = registry_check(spec.image)
    if why:
        sentence = f"{spec.image} was not checked: {why}"
        return ([sentence], []) if built_in else ([], [sentence])
    arches, failure = docker.image_arches(spec.image)
    if failure:
        return [f"{spec.image} could not be found: {failure}"], []
    if arches is None:
        return [], [f"{spec.image} exists, but its registry does not say what it was built for."]
    problems: list[str] = []
    if here and here not in arches:
        problems.append(f"{spec.image} is built for {', '.join(arches)}, not for this machine ({here}).")
    if built_in:
        if "arm64" not in arches:
            problems.append(f"{spec.image} is built for {', '.join(arches)}; a DGX Spark needs arm64.")
        claimed = set(spec.arch) - set(arches)
        if claimed:
            problems.append(f"`arch` claims {', '.join(sorted(claimed))}, which the registry does not list.")
    notes = [] if problems else [f"{spec.image} exists and is built for {', '.join(arches)}."]
    return problems, notes


class Definitions:
    def __init__(
        self,
        *,
        catalog: Callable[[], Catalog],
        reload: Callable[[], Catalog],
        store: AppStore,
        docker: Docker,
        arch: Callable[[], str | None],
        port_refusal: Callable[[AppSpec], str | None],
        fetch: Callable[[str], tuple[str, str]],
        registry_check: Callable[[str], str | None] = registry_refusal,
    ) -> None:
        self._catalog = catalog
        self._reload = reload
        self._store = store
        self._docker = docker
        self._arch = arch
        self._port_refusal = port_refusal
        self._fetch = fetch
        self._registry_check = registry_check
        # Validate-then-write is one step: two saves on one port at once must
        # not both pass the collision check.
        self._write_lock = threading.RLock()

    @property
    def lock(self) -> threading.RLock:
        """Held by every write to a custom app's folder -- definitions and
        pictures alike -- so a picture change and a definition delete cannot
        interleave."""
        return self._write_lock

    def _spec(self, app_id: str) -> AppSpec:
        spec = self._catalog().specs.get(app_id)
        if spec is None:
            raise AppError("unknown_app", f"There is no app called {app_id!r} in the catalog.", 404)
        return spec

    def _image_findings(self, spec: AppSpec) -> tuple[list[str], list[str]]:
        return image_findings(spec, docker=self._docker, here=self._arch(), registry_check=self._registry_check)

    def validate(self, *, text: Any = None, draft: Any = None, check_image: bool = False) -> dict:
        try:
            if text is None:
                text = draftmod.to_yaml(draft)
            if not isinstance(text, str):
                raise SpecError(["Send the definition as YAML text or as a draft."])
            spec = parse_text(text, source="custom")
        except SpecError as exc:
            return {"ok": False, "problems": exc.problems, "notes": [], "draft": None,
                    "yaml": text if isinstance(text, str) else None}
        problems: list[str] = []
        notes: list[str] = []
        catalog = self._catalog()
        existing = catalog.specs.get(spec.id)
        if existing is not None and existing.source == "builtin":
            notes.append(f"Saving it replaces the built-in {existing.title} on this machine.")
        for other in catalog.specs.values():
            if other.id != spec.id and other.ui_port == spec.ui_port:
                problems.append(f"Port {spec.ui_port} is already used by {other.title}; pick another.")
        refusal = self._port_refusal(spec)
        if refusal:
            problems.append(refusal)
        here = self._arch()
        if spec.arch and here and here not in spec.arch:
            problems.append(f"It is built for {', '.join(spec.arch)} and this machine is {here}.")
        if check_image:
            more, said = self._image_findings(spec)
            problems += more
            notes += said
        return {"ok": not problems, "problems": problems, "notes": notes,
                "draft": draftmod.from_spec(spec), "yaml": text}

    def import_url(self, url: Any) -> dict:
        if not isinstance(url, str) or not url.strip():
            raise AppError("url_required", "Paste the link to an app.yaml.")
        try:
            normalised, text = self._fetch(url)
        except ImportRefused as exc:
            raise AppError("import_refused", str(exc)) from None
        return {**self.validate(text=text, check_image=True), "url": normalised}

    def read(self, app_id: str) -> dict:
        spec = self._spec(app_id)
        folder = self._catalog().folders.get(app_id) or builtin_root() / app_id
        path = folder / "app.yaml"
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            text = ""
        return {"id": app_id, "source": spec.source, "editable": spec.source == "custom",
                "yaml": text, "draft": draftmod.from_spec(spec)}

    def save(self, app_id: str, *, text: Any, draft: Any, running: bool) -> AppSpec:
        with self._write_lock:
            return self._save(app_id, text=text, draft=draft, running=running)

    def _save(self, app_id: str, *, text: Any, draft: Any, running: bool) -> AppSpec:
        result = self.validate(text=text, draft=draft)
        if not result["ok"]:
            raise AppError("invalid_definition", "The definition was not saved.", 400, result["problems"])
        spec = parse_text(result["yaml"], source="custom")
        if spec.id != app_id:
            raise AppError("id_mismatch", f"The definition's id is {spec.id!r}, not {app_id!r}.")
        if running:
            raise AppError(
                "app_running",
                f"{spec.title} is running. Stop it first; the new definition applies at its next change.",
                409,
            )
        self._store.write_definition(app_id, result["yaml"])
        self._reload()
        return spec

    def set_screenshots(self, app_id: str, entries: list[tuple[str, str]]) -> None:
        """Rewrite the custom definition's `screenshots:` list as *entries*,
        every file in order with its caption (empty allowed). Validated like any
        save, so the file stays one a hand-edit could have written; a refusal
        writes nothing."""
        with self._write_lock:
            path = self._store.definition_path(app_id)
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as exc:
                raise AppError("media_refused", f"app.yaml could not be read: {exc}") from None
            if entries:
                raw["screenshots"] = [{"file": f, "caption": c} for f, c in entries]
            else:
                raw.pop("screenshots", None)
            text = yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, width=100)
            try:
                parse_text(text, folder=path.parent, source="custom")
            except SpecError as exc:
                raise AppError("media_refused", "The screenshots were not changed.", 400, exc.problems) from None
            try:
                self._store.write_definition(app_id, text)
            except OSError as exc:
                raise AppError("media_refused", f"app.yaml could not be written: {exc}") from None

    def delete(self, app_id: str, *, in_use: bool) -> None:
        """*in_use*: a job is running for it or a container exists. Either way
        the definition is what manages it, so it stays until Remove."""
        spec = self._spec(app_id)
        if spec.source != "custom":
            raise AppError("builtin_read_only", f"{spec.title} ships with derate and cannot be deleted here.", 409)
        if in_use or self._store.get(app_id) is not None:
            raise AppError("installed", f"{spec.title} is installed or being installed. Remove it first.", 409)
        with self._write_lock:
            self._store.delete_definition(app_id)
        self._reload()
