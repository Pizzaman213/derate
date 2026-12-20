"""Installing, changing and removing apps: the one object the routes call.

**Every change to a running app is the same five steps.** Install, a model
change, a password reset and a key renewal all end in a container made from
the current definition: pull, a key secret (minted, or rotated in place),
render, recreate on the same volume, wait for the page to answer. One path
means one place where the secret is handled, and a model change on an app
that takes its model from ``env`` -- which needs the key again, because both
ride the same container environment -- needs no special case. The cost is
that a model change rotates the key's secret; its id, its usage history and
its limits stay.

**The secret is never written by derate.** It exists in this process for the
length of a job and then in the app's container and volume. ``apps.json``
holds the key id. The dashboard password lives in the container's
environment; when a recreate has to carry it over it is read back from there
(anyone in the docker group can read it the same way -- that is the
boundary, not derate's own disk).

**The busy state is the server's.** A job runs on a thread and the routes
answer 202; ``job.running`` is what the screen disables its buttons on, the
same discipline as ``POST /api/links/tune`` and ``POST /api/update``.
"""

from __future__ import annotations

import logging
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from typing import Any, Callable

from backend.cluster.registry.probe import local_arch
from backend.core.netports import port_is_free
from backend.core.redaction import Redactor

from . import draft as draftmod, ownership
from .catalog import Catalog, load_catalog
from .definitions import Definitions
from .pictures import Pictures
from .docker import AppState, Docker, DockerError
from .errors import AppError
from .fitness import best as best_fit
from .fitness import check as check_fit
from .fitness import models_for
from .importer import fetch, registry_refusal
from .login import LOGIN_USER, login_answer, login_for_change, new_login
from .render import RenderError, Values, build_tar, render
from . import media as mediamod
from .spec import CATEGORIES, AppSpec, placeholders_in
from .store import AppRecord, AppStore
from .appkeys import AppKeys, AuditKey
from .usage import AppUsage

log = logging.getLogger(__name__)

READY_TIMEOUT_S = 120.0
#: An app's key is renewed this long before it expires, so a coordinator that
#: was down for a day or two still renews in time.
ROTATE_BEFORE_S = 3 * 86400
#: How often the rotation loop looks. Hourly is plenty against a 30-day key.
ROTATE_CHECK_S = 3600.0
ROTATION_ACTOR = "system:key-rotation"
READY_POLL_S = 2.0
#: `docker ps` answers every app at once; the screen and the topology both
#: poll, so one answer serves both for this long.
STATES_TTL_S = 3.0
DEFAULT_CONTEXT = 8192
MAX_LOG_LINES = 500

#: What each change does, so a caller names the change and cannot pass a
#: contradictory set of switches.
CHANGES = {
    "model": {"new_password": False, "new_key": False},
    "password": {"new_password": True, "new_key": False},
    "rotate": {"new_password": False, "new_key": True},
}

#: The label each docker state is shown with, here and on the Cluster tab.
STATE_LABELS = {
    "absent": "Not installed",
    "created": "Created",
    "running": "Running",
    "exited": "Stopped",
    "restarting": "Restarting",
    "paused": "Paused",
    "dead": "Dead",
    "removing": "Removing",
    "unknown": "Unknown",
}


@dataclass
class Job:
    action: str
    running: bool
    step: str
    message: str
    started_at: float
    error: str | None = None
    finished_at: float | None = None

    def payload(self) -> dict:
        return {
            "action": self.action,
            "running": self.running,
            "step": self.step,
            "message": self.message,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


def _http_ready(url: str, statuses: tuple[int, ...]) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:  # noqa: S310 -- loopback only
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except (OSError, ValueError):
        return False
    return not statuses or code in statuses


def _thread(target: Callable[[], None], name: str) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()


class AppManager:
    def __init__(
        self,
        *,
        keys: Callable[[], Any],
        index: Callable[[], Any],
        port: int,
        docker: Docker | None = None,
        store: AppStore | None = None,
        catalog: Callable[[], Catalog] | None = None,
        redact: Callable[[str], str] | None = None,
        port_free: Callable[[int], bool] = port_is_free,
        ready: Callable[[str, tuple[int, ...]], bool] = _http_ready,
        spawn: Callable[[Callable[[], None], str], None] = _thread,
        arch: Callable[[], str | None] = lambda: local_arch() or None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        fetch_url: Callable[[str], tuple[str, str]] = fetch,
        ready_timeout_s: float = READY_TIMEOUT_S,
        registry_check: Callable[[str], str | None] | None = None,
        usage: AppUsage | None = None,
        audit_key: AuditKey | None = None,
        pull_check: Callable[[str], str | None] = lambda image: registry_refusal(image, private_ok=True),
    ) -> None:
        self._keys = keys
        self._index = index
        self._port = port
        self._docker = docker or Docker()
        self._store = store or AppStore()
        self._load = catalog or (lambda: load_catalog(custom=self._store.custom_root))
        self._redact = redact or Redactor().scrub
        self._port_free = port_free
        self._ready = ready
        self._spawn = spawn
        self._arch = arch
        self._clock = clock
        self._sleep = sleep
        self._ready_timeout_s = ready_timeout_s
        self._pull_refusal = pull_check
        self._usage = usage
        self.keys = AppKeys(keys, audit_key)
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._catalog: Catalog | None = None
        self._states: tuple[float, dict | None] | None = None
        self._closing = threading.Event()
        extra = {"registry_check": registry_check} if registry_check else {}
        self.definitions = Definitions(
            catalog=self.catalog, reload=self.reload, store=self._store, docker=self._docker,
            arch=self._arch, port_refusal=self._port_refusal, fetch=fetch_url, **extra,
        )
        self.pictures = Pictures(
            catalog=self.catalog, one=self.one, reload=self.reload,
            store=self._store, definitions=self.definitions,
        )

    # -- catalog --------------------------------------------------------------

    def catalog(self) -> Catalog:
        with self._lock:
            if self._catalog is None:
                self._catalog = self._load()
            return self._catalog

    def reload(self) -> Catalog:
        with self._lock:
            self._catalog = self._load()
            return self._catalog

    def _spec(self, app_id: str, *, orphan_ok: bool = False) -> AppSpec:
        spec = self.catalog().specs.get(app_id)
        if spec is not None:
            return spec
        if orphan_ok and self._is_orphan(app_id):
            return ownership.orphan_spec(app_id)
        raise AppError("unknown_app", f"There is no app called {app_id!r} in the catalog.", 404)

    # An installed app whose definition stopped loading -- a custom file edited
    # by hand, a stricter parser after an upgrade -- still has a container and
    # a key. It must stay stoppable and removable, or the only way out is
    # `docker rm` by hand and a key nobody can find.

    def _is_orphan(self, app_id: str) -> bool:
        if app_id in self.catalog().specs:
            return False
        return self._store.get(app_id) is not None or app_id in (self._states_now() or {})

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}/v1"

    # -- reading --------------------------------------------------------------

    def _states_now(self, *, fresh: bool = False) -> dict[str, AppState] | None:
        now = self._clock()
        with self._lock:
            cached = self._states
        if not fresh and cached is not None and now - cached[0] < STATES_TTL_S:
            return cached[1]
        states = self._docker.states()
        with self._lock:
            self._states = (now, states)
        return states

    def _forget_states(self) -> None:
        with self._lock:
            self._states = None

    def _index_or_none(self):
        try:
            return self._index()
        except Exception:  # noqa: BLE001 -- a gateway still starting has no index yet
            log.debug("routing index unavailable", exc_info=True)
            return None

    def _arch_refusal(self, spec: AppSpec) -> str | None:
        here = self._arch()
        if spec.arch and here and here not in spec.arch:
            return (
                f"{spec.image} is built for {', '.join(spec.arch)} and this machine is {here}, "
                "so it cannot run here."
            )
        return None

    def _port_refusal(self, spec: AppSpec) -> str | None:
        if spec.ui_port == self._port:
            return f"Port {spec.ui_port} is this gateway's own port; pick another."
        return None

    def _key_payload(self, record: AppRecord) -> dict:
        try:
            key = self._keys().get_key(record.key_id)
        except Exception:  # noqa: BLE001 -- the key store answering is not this card's problem
            key = None
        if key is None or key.deleted_at is not None:
            return {"key_name": "", "key_expires_at": None, "key_status": "missing", "key_rotates_at": None}
        status = key.status.value
        if status == "active" and key.expires_at is not None and key.expires_at <= self._clock():
            status = "expired"
        rotates = key.expires_at - ROTATE_BEFORE_S if key.expires_at is not None else None
        return {"key_name": key.name, "key_expires_at": key.expires_at, "key_status": status,
                "key_rotates_at": rotates}

    def entry(self, spec: AppSpec, *, states, records, index) -> dict:
        record = records.get(spec.id)
        state, detail, _ = ("unknown", None, "") if states is None else states.get(spec.id, ("absent", None, ""))
        with self._lock:
            job = self._jobs.get(spec.id)
        orphan = spec.source == "orphan"
        seen = (states or {}).get(spec.id)
        foreign = seen is not None and not ownership.is_ours(record, seen) and not (job and job.running)
        refusal = (
            ownership.foreign_reason(spec, record is not None) if foreign
            else ownership.orphan_reason(spec.id, self.catalog().problems) if orphan
            else self._arch_refusal(spec) or self._port_refusal(spec)
        )
        chosen = best_fit(spec, index) if index is not None and not orphan else None
        installed = None
        if record is not None:
            installed = {
                **{f: getattr(record, f) for f in ("model", "key_id", "installed_at", "installed_by", "login_user")},
                **self._key_payload(record),
            }
        return {
            "id": spec.id,
            "title": spec.title,
            "publisher": spec.publisher,
            "licence": spec.licence,
            "category": spec.category,
            "tags": list(spec.tags),
            "links": dict(spec.links),
            "version": {"tested": spec.version_tested, "date": spec.version_date},
            **self.pictures.payload(spec.id),
            "blurb": spec.blurb,
            "image": spec.image,
            "arch": list(spec.arch),
            "ui_port": spec.ui_port,
            "ui_path": spec.ui_path,
            "source": spec.source,
            "overrides": spec.overrides,
            "editable": spec.source == "custom",
            "orphan": orphan,
            "foreign": foreign,
            "needs": {"tools": spec.needs_tools, "min_context": spec.min_context},
            "has_login": spec.has_login,
            "password_reset": spec.has_login and spec.login_reset,
            "installable": refusal is None,
            "refusal": refusal,
            "state": state,
            "state_label": STATE_LABELS.get(state, state),
            "state_detail": detail,
            "installed": installed,
            "job": job.payload() if job else None,
            "models": (
                [f.payload() for f in models_for(spec, index)] if index is not None and not orphan else []
            ),
            # What Install would start it on, so the card can say so before
            # anything is pressed; None with no fit (the models list says why).
            "start_model": chosen.name if chosen else None,
        }

    def listing(self) -> dict:
        catalog = self.catalog()
        states = self._states_now()
        records = self._store.all()
        index = self._index_or_none()
        return {
            "host_arch": self._arch(),
            "custom_dir": str(self._store.custom_root),
            "docker": states is not None,
            "docker_reason": None if states is not None else (
                "docker cannot be reached from this process, so no app can be installed or "
                "managed. Check that the docker CLI is installed and the socket is mounted."
            ),
            "defaults": draftmod.defaults(),
            "categories": list(CATEGORIES),
            "media_limits": mediamod.limits(),
            "problems": [
                {"source": p.source, "folder": p.folder, "problem": p.problem} for p in catalog.problems
            ],
            "apps": [
                self.entry(spec, states=states, records=records, index=index)
                for spec in sorted(
                    [*catalog.specs.values(), *self._orphans(states, records)], key=lambda s: s.title.lower()
                )
            ],
        }

    def _orphans(self, states, records) -> list[AppSpec]:
        ids = (set(records) | set(states or {})) - set(self.catalog().specs)
        return [ownership.orphan_spec(i) for i in sorted(ids)]

    def one(self, app_id: str) -> dict:
        spec = self._spec(app_id, orphan_ok=True)
        return self.entry(spec, states=self._states_now(), records=self._store.all(), index=self._index_or_none())

    def on_node(self) -> list[dict]:
        """What the Cluster tab draws: every app of ours with a container, as a
        client of /v1 wired off API Output, with what its own key has used."""
        states = self._states_now() or {}
        try:
            records = self._store.all()
        except AppError as exc:  # said in full on the Apps page; the cluster still draws
            log.debug("%s", exc.detail)  # polled every few seconds
            return []
        specs = {**{s.id: s for s in self._orphans(states, records)}, **self.catalog().specs}
        used: dict[str, dict] = {}
        if self._usage is not None:
            try:
                used = self._usage.for_keys([r.key_id for r in records.values()])
            except Exception:  # noqa: BLE001 -- usage is a reading, never a reason the plate fails
                log.debug("app usage unavailable", exc_info=True)
        out = []
        for app_id, spec in sorted(specs.items()):
            state, record = states.get(app_id), records.get(app_id)
            if state is None or not ownership.is_ours(record, state):
                continue
            out.append({
                "id": spec.id, "title": spec.title, "state": state[0],
                "state_label": STATE_LABELS.get(state[0], state[0]), "state_detail": state[1],
                "model": record.model,
                "ui_port": spec.ui_port, "ui_path": spec.ui_path,
                "icon_url": self.pictures.payload(app_id)["icon_url"],
                "key_id": record.key_id,
                "last_used_at": self._last_used(record),
                # None when telemetry is off; zeros are a measurement of nothing.
                "usage": used.get(record.key_id),
            })
        return out

    def _last_used(self, record: AppRecord) -> float | None:
        try:
            key = self._keys().get_key(record.key_id)
        except Exception:  # noqa: BLE001
            return None
        return key.last_used_at if key is not None else None

    # -- jobs -----------------------------------------------------------------

    def _begin(self, app_id: str, action: str, message: str) -> None:
        with self._lock:
            job = self._jobs.get(app_id)
            if job is not None and job.running:
                raise AppError("already_running", f"{job.message} Wait for it to finish.", 409)
            self._jobs[app_id] = Job(action, True, "queued", message, self._clock())

    def _step(self, app_id: str, step: str, message: str) -> None:
        with self._lock:
            job = self._jobs[app_id]
            job.step, job.message = step, message

    def _finish(self, app_id: str, error: str | None, message: str) -> None:
        with self._lock:
            job = self._jobs[app_id]
            job.running = False
            job.error = error
            job.message = message
            job.finished_at = self._clock()
        self._forget_states()

    def _run_job(self, spec: AppSpec, failed: str, body: Callable[[], None],
                 on_fail: Callable[[], None] | None = None) -> None:
        """Run *body* as this app's job: success, a sentence, or an undo."""
        try:
            body()
        except Exception as exc:  # noqa: BLE001 -- every failure ends on the card, never lost
            if not isinstance(exc, (DockerError, RenderError, ValueError)):
                log.exception("app job failed for %s", spec.id)
            if on_fail is not None:
                on_fail()
            self._finish(spec.id, self._redact(str(exc)), failed)
            return
        self._finish(spec.id, None, f"{spec.title} is running.")

    def _busy(self, app_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(app_id)
            return bool(job and job.running)

    def _require_idle(self, app_id: str) -> None:
        if self._busy(app_id):
            raise AppError("already_running", "A change to this app is still running. Wait for it to finish.", 409)

    def _require_docker(self) -> dict[str, AppState]:
        states = self._states_now(fresh=True)
        if states is None:
            raise AppError(
                "docker_unavailable",
                "docker cannot be reached from this process. Check that the docker CLI is installed "
                "and the socket is mounted.",
                503,
            )
        return states

    def _require_fit(self, spec: AppSpec, model: Any) -> str:
        index = self._index_or_none()
        if index is None:
            raise AppError("not_ready", "The gateway has not built its routing table yet; try again in a moment.", 503)
        if model is None or (isinstance(model, str) and not model.strip()):
            chosen = best_fit(spec, index)
            if chosen is None:
                reasons = [f.reason for f in models_for(spec, index) if f.reason][:3]
                raise AppError(
                    "no_model_fits",
                    f"No model this cluster serves can run {spec.title} yet."
                    + (" " + " ".join(reasons) if reasons else " Serve a chat model first."),
                )
            return chosen.name
        if not isinstance(model, str):
            raise AppError("model_required", f"Name the model {spec.title} should start on, or leave it out.")
        model = model.strip()
        fit = check_fit(spec, model, index)
        if not fit.ok:
            raise AppError("model_refused", fit.reason or "", 400)
        return model

    def _context(self, model: str, spec: AppSpec) -> int:
        index = self._index_or_none()
        known = index.context_length.get(model) if index is not None else None
        return int(known or spec.min_context or DEFAULT_CONTEXT)

    # -- install and changes --------------------------------------------------

    def install(self, app_id: str, model: Any = None, *, actor: str) -> dict:
        spec = self._spec(app_id)
        self._require_idle(app_id)
        refusal = (
            self._arch_refusal(spec) or self._port_refusal(spec)
            or self._pull_refusal(spec.image)
        )
        if refusal:
            raise AppError("not_installable", refusal)
        states = self._require_docker()
        if app_id in states:
            ownership.require_ours(self._store.get(app_id), spec, states, "install")
        if app_id in self._store.all():
            raise AppError(
                "already_installed", f"{spec.title} is already installed. Remove it first to install again.", 409
            )
        model = self._require_fit(spec, model)
        if not self._port_free(spec.ui_port):
            raise AppError(
                "port_in_use",
                f"Port {spec.ui_port} is already in use on this machine, and {spec.title} needs it. "
                "Stop whatever holds it, then install again.",
                409,
            )
        login = new_login() if spec.has_login else None
        self._begin(app_id, "install", f"Installing {spec.title}.")
        undoing: list[AppRecord] = []

        def body() -> None:
            self._step(spec.id, "pull", f"Pulling {spec.image}.")
            self._docker.pull(spec.image)
            self._step(spec.id, "key", "Creating its key.")
            minted = self.keys.mint(spec, actor)
            record = AppRecord(spec.id, model, minted.key.key_id, self._clock(), actor,
                               login[0] if login else None, stamped=True)
            undoing.append(record)
            self._store.put(record)
            self._deploy(spec, record, minted.secret_once, login, replace_old=False)

        def undo() -> None:
            # An install either finishes or leaves nothing behind but the volume.
            if undoing:
                self._rollback(spec, undoing[0], actor)

        self._spawn(
            lambda: self._run_job(spec, f"{spec.title} was not installed.", body, undo), f"derate-app-{app_id}"
        )
        return {"started": True, "login": login_answer(login)}

    def _deploy(self, spec: AppSpec, record: AppRecord, secret: str, login: tuple[str, str] | None,
                *, all_files: bool = True, replace_old: bool = True) -> None:
        """Create the container from *spec* and wait for it to answer.

        Only a change replaces the one that is there, and only if it is ours
        still. An install never does: a name taken while it was pulling is
        another derate's app, and docker refuses the second one by name.

        *all_files* False is a key rotation or a new password: only the files
        that carry the key are rewritten, so whatever the operator changed
        inside the app -- Hermes' own default model in config.yaml -- survives
        the monthly rotation instead of snapping back to derate's first pick.
        """
        values = Values(self.base_url, secret, record.model, self._context(record.model, spec))
        rendered = render(spec, values, login=login)
        files = rendered.files if all_files else {
            dest: text for dest, text in rendered.files.items() if "api_key" in placeholders_in(spec.files[dest])
        }
        self._step(spec.id, "container", "Creating the container.")
        if replace_old:
            ownership.require_ours(record, spec, self._require_docker(), "replace")
            self._docker.remove(spec)
        self._docker.create(spec, rendered.env, rendered.command, ownership.stamp(record))
        if not record.stamped:
            self._store.put(replace(record, stamped=True))
        if files:
            self._docker.copy_in(spec, build_tar(spec.data or "/", files, clock=self._clock))
        self._docker.start(spec)
        self._forget_states()
        self._step(spec.id, "ready", f"Waiting for {spec.title} to answer on port {spec.ui_port}.")
        self._wait_ready(spec)

    def _wait_ready(self, spec: AppSpec) -> None:
        url = f"http://127.0.0.1:{spec.ui_port}{spec.ready_path or spec.ui_path}"
        deadline = self._clock() + self._ready_timeout_s
        while True:
            if self._closing.is_set():
                raise DockerError(f"derate stopped while {spec.title} was starting; check it once derate is back.")
            if self._ready(url, spec.ready_status):
                return
            state = (self._states_now(fresh=True) or {}).get(spec.id, ("absent", ""))[0]
            if state in ("exited", "dead", "absent"):
                raise DockerError(
                    f"{spec.title} stopped while starting ({state}). Its last log lines say: "
                    + " | ".join(self.logs(spec.id, 5)["lines"])
                )
            if self._clock() >= deadline:
                raise DockerError(
                    f"{spec.title} did not answer on port {spec.ui_port} within "
                    f"{int(self._ready_timeout_s)} seconds. Its last log lines say: "
                    + " | ".join(self.logs(spec.id, 5)["lines"])
                )
            self._sleep(READY_POLL_S)

    def _rollback(self, spec: AppSpec, record: AppRecord, actor: str) -> None:
        # The container first: one left behind without its record would be
        # nobody's, and Remove would refuse it.
        try:
            if ownership.made_by(record, self._require_docker().get(spec.id)):
                self._docker.remove(spec)
            self._forget(record, actor)
        except Exception:  # noqa: BLE001 -- what is left is on the card, with Remove
            log.warning("rollback stopped for app %s", spec.id, exc_info=True)

    def _forget(self, record: AppRecord, actor: str) -> None:
        """Its key and its record, the key even when the record cannot be written."""
        try:
            self.keys.delete(record.key_id, actor)
        except Exception:  # noqa: BLE001 -- a key already gone is the goal
            log.warning("could not delete app key %s", record.key_id, exc_info=True)
        self._store.delete(record.app_id)

    def _installed(self, app_id: str) -> tuple[AppSpec, AppRecord]:
        spec = self._spec(app_id)
        record = self._store.get(app_id)
        ownership.require_ours(record, spec, self._require_docker(), "change")
        return spec, record

    def _current_login(self, spec: AppSpec, record: AppRecord) -> tuple[str, str] | None:
        if not spec.has_login:
            return None
        env = self._docker.env_of(spec)
        password = env.get(spec.login_password_env or "")
        user = env.get(spec.login_user_env or "") or record.login_user or LOGIN_USER
        return (user, password) if password else None

    def _change(self, app_id: str, action: str, *, actor: str, model: Any = None) -> dict:
        how = CHANGES[action]
        spec, record = self._installed(app_id)
        self._require_idle(app_id)
        model = self._require_fit(spec, model) if action == "model" else record.model
        login, new_password = login_for_change(
            spec, self._current_login(spec, record), new_password=how["new_password"]
        )
        messages = {
            "model": f"Switching {spec.title} to {model}.",
            "password": f"Setting a new password for {spec.title}.",
            "rotate": f"Renewing {spec.title}'s key.",
        }
        self._begin(app_id, action, messages[action])

        def body() -> None:
            self._step(spec.id, "pull", f"Pulling {spec.image}.")
            self._docker.pull(spec.image)
            self._step(spec.id, "key", "Renewing its key." if how["new_key"] else "Rotating its key.")
            current = self._store.get(app_id)
            if current is None or current.key_id != record.key_id:
                # Removed (or changed) while this job was queued: never bring
                # a removed app's key back.
                raise AppError("gone", f"{spec.title} was removed; nothing was renewed.", 409)
            if how["new_key"]:
                minted = self.keys.renewed(spec, record.key_id, actor)
            else:
                minted = self.keys.rotated(record.key_id, actor)
            user = login[0] if login else record.login_user
            changed = replace(record, model=model, key_id=minted.key.key_id, login_user=user)
            self._store.put(changed)
            self._deploy(spec, changed, minted.secret_once, login, all_files=action == "model")

        self._spawn(
            lambda: self._run_job(spec, f"{spec.title} could not be changed.", body), f"derate-app-{app_id}"
        )
        return {"started": True, "login": login_answer(login) if new_password else None}

    def set_model(self, app_id: str, model: Any, *, actor: str) -> dict:
        return self._change(app_id, "model", actor=actor, model=model)

    def reset_password(self, app_id: str, *, actor: str) -> dict:
        spec = self._spec(app_id)
        if not spec.has_login:
            raise AppError("no_login", f"{spec.title} has no login for derate to reset.", 409)
        if not spec.login_reset:
            raise AppError(
                "no_reset",
                f"{spec.title} reads its login only when it first starts, so derate cannot change "
                f"the password; change it inside {spec.title}.",
                409,
            )
        return self._change(app_id, "password", actor=actor)

    def renew_key(self, app_id: str, *, actor: str) -> dict:
        return self._change(app_id, "rotate", actor=actor)

    # -- lifecycle ------------------------------------------------------------

    def _container_op(self, app_id: str, op: str) -> dict:
        spec = self._spec(app_id, orphan_ok=True)
        self._require_idle(app_id)
        states = self._require_docker()
        ownership.require_ours(self._store.get(app_id), spec, states, op)
        if app_id not in states:
            raise AppError("not_installed", f"{spec.title} has no container to {op}.", 409)
        try:
            getattr(self._docker, op)(spec)
        except DockerError as exc:
            raise AppError("docker_failed", str(exc), 502) from None
        self._forget_states()
        return {"ok": True}

    def start(self, app_id: str) -> dict:
        return self._container_op(app_id, "start")

    def stop(self, app_id: str) -> dict:
        return self._container_op(app_id, "stop")

    def restart(self, app_id: str) -> dict:
        return self._container_op(app_id, "restart")

    def uninstall(self, app_id: str, *, purge: bool, actor: str) -> dict:
        spec = self._spec(app_id, orphan_ok=True)
        # Claim the job slot, not just check it: a renewal queued in the gap
        # would otherwise re-mint the key this is about to delete.
        self._begin(app_id, "remove", f"Removing {spec.title}.")
        try:
            return self._uninstall(spec, app_id, purge=purge, actor=actor)
        finally:
            with self._lock:
                self._jobs.pop(app_id, None)

    def _uninstall(self, spec: AppSpec, app_id: str, *, purge: bool, actor: str) -> dict:
        record, states = self._store.get(app_id), self._require_docker()
        if record and not ownership.is_ours(record, states.get(app_id)):
            self._forget(record, actor)  # what is there now is another derate's
            return {"removed": True, "purged": False}
        ownership.require_ours(record, spec, states, "remove")
        try:
            self._docker.remove(spec)
            if purge and spec.data:
                self._docker.remove_volume(spec)
        except DockerError as exc:
            raise AppError("docker_failed", str(exc), 502) from None
        self._forget_states()
        self._forget(record, actor)
        return {"removed": True, "purged": bool(purge and spec.data)}

    def logs(self, app_id: str, tail: int = 50) -> dict:
        spec = self._spec(app_id, orphan_ok=True)
        tail = max(1, min(int(tail), MAX_LOG_LINES))
        ownership.require_ours(self._store.get(app_id), spec, self._require_docker(), "read logs from")
        try:
            text = self._docker.logs(spec, tail)
        except DockerError as exc:
            raise AppError("docker_failed", str(exc), 502) from None
        return {"lines": [self._redact(line) for line in text.splitlines()][-tail:]}

    # -- definitions (the form's), delegated ----------------------------------

    def _container_of_ours(self, app_id: str) -> str | None:
        seen = (self._states_now(fresh=True) or {}).get(app_id)
        return seen.state if seen and ownership.is_ours(self._store.get(app_id), seen) else None

    def save_definition(self, app_id: str, *, text: Any = None, draft: Any = None) -> dict:
        self._require_idle(app_id)
        running = self._container_of_ours(app_id) == "running"
        self.definitions.save(app_id, text=text, draft=draft, running=running)
        return {"ok": True, "app": self.one(app_id)}

    def delete_definition(self, app_id: str) -> dict:
        in_use = self._busy(app_id) or self._container_of_ours(app_id) is not None
        with self.definitions.lock:  # never mid-way through a picture change
            self.definitions.delete(app_id, in_use=in_use)
        return {"deleted": True}

    # -- the key rotates itself -------------------------------------------------

    def rotate_due(self) -> list[str]:
        """Renew every installed app's key that is within ROTATE_BEFORE_S of
        expiring, or already expired. Answers the ids it started.

        A renewal keeps the key id with a new secret and expiry, rewrites only
        the files that carry it and recreates the container on the same volume
        (the app is down for that restart). A failure is left on the card as
        the job's error and retried on the next pass."""
        started: list[str] = []
        now = self._clock()
        for app_id, record in sorted(self._store.all().items()):
            if app_id not in self.catalog().specs or self._busy(app_id):
                continue
            key = self._key_payload(record)
            # Only a key that is still there is renewed. A DISABLED or DELETED
            # one is an operator cutting the app off, and a store that could
            # not be read is not evidence of anything: neither is renewed or
            # replaced by this pass, only by "Renew key now".
            if key["key_status"] not in ("active", "expired"):
                continue
            due = key["key_status"] == "expired" or (
                key["key_expires_at"] is not None and key["key_expires_at"] - now <= ROTATE_BEFORE_S
            )
            if not due:
                continue
            try:
                self.renew_key(app_id, actor=ROTATION_ACTOR)
                started.append(app_id)
            except AppError as exc:
                log.warning("app %s: key rotation not started: %s", app_id, exc.detail)
        return started

    def start_rotation(self) -> None:
        """The background pass, once at start and then every ROTATE_CHECK_S."""
        def loop() -> None:
            while not self._closing.is_set():
                try:
                    for app_id in self.rotate_due():
                        log.info("app %s: key rotation started", app_id)
                except Exception:  # noqa: BLE001 -- the loop outlives one bad pass
                    log.exception("app key rotation pass failed")
                self._closing.wait(ROTATE_CHECK_S)

        threading.Thread(target=loop, name="derate-app-key-rotation", daemon=True).start()

    def close(self) -> None:
        self._closing.set()
