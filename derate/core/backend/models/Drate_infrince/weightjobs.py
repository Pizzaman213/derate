"""Weight downloads on this node, one ``prefetch_worker`` process per job.

This was ``deploy/prefetch.py::Prefetcher`` until the Drate_infrince cutover
moved the body here, where it runs on the node that will serve the weights:
every node downloads its own, and the container runs ``HF_HUB_OFFLINE=1``.
``deploy/prefetch.py`` is the coordinator's client of ``/agent/weights`` on
its own node, so the gateway's download routes ask this class over HTTP.
"""

from __future__ import annotations

import logging
import os
import pwd
import secrets
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from backend.cluster.registry import modelcache

from . import container

log = logging.getLogger(__name__)

#: How long a finished download stays listed -- the same linger as provider pulls.
_DONE_LINGER_S = 20.0
#: Grace between SIGTERM and SIGKILL on pause.
_TERM_GRACE_S = 5.0
WORKER_MODULE = "backend.models.deploy.prefetch_worker"
#: What a download worker inherits: where to find python and the hub's own
#: configuration and credentials. Nothing else from this process's environment.
WORKER_ENV_NAMES = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
    "XDG_CACHE_HOME", "HF_HOME", "HF_ENDPOINT", "HF_HUB_ENABLE_HF_TRANSFER", "HF_XET_HIGH_PERFORMANCE",
    "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "DERATE_HF_TOKEN",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
})


class WeightJobs:
    """Weight downloads, one ``prefetch_worker`` process per job.

    Each job is its own session, so pause is a signal to its process group
    and resume is a second spawn: the hub library resumes ``.incomplete``
    blobs. Progress is read off the cache folder's ``blobs/`` (the measure
    ``registry/modelcache.py`` already uses), never from the worker, so the
    figure is what is on disk. One job per repository at a time: two
    revisions share one ``blobs/`` folder, so the byte count could not tell
    them apart anyway, and a second request joins the running or paused one.
    Process-local and not persisted: a record that survived a restart would
    describe a process that no longer exists.
    """

    def __init__(
        self,
        cache_dir: Path | None,
        *,
        python: str = sys.executable,
        worker_module: str = WORKER_MODULE,
        poll_s: float = 1.0,
        env: dict[str, str] | None = None,
    ) -> None:
        self._cache_dir = cache_dir
        self._python = python
        self._worker_module = worker_module
        self._poll_s = poll_s
        self._env = env
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()

    def _resolve_cache(self) -> Path:
        if self._cache_dir is None:
            raise ValueError("no HuggingFace cache directory is configured on this node.")
        return Path(self._cache_dir)

    # -- public --------------------------------------------------------------

    def start(
        self,
        repo_id: str,
        *,
        revision: str | None = None,
        patterns: tuple[str, ...] | list[str] = (),
        total_bytes: int | None,
        resume_paused: bool = False,
    ) -> dict:
        cache = self._resolve_cache()
        wanted = (repo_id, revision, tuple(patterns))
        with self._lock:
            # One job per (repo, revision, patterns): a second request for the
            # same download joins it; a different file set of the same repo
            # (a GGUF blob beside the whole repository) is its own job.
            for job in self._jobs.values():
                same = (job["repo_id"], job["revision"], tuple(job["patterns"])) == wanted
                if same and job["status"] in ("running", "paused"):
                    if job["status"] == "paused" and resume_paused:
                        return self._resume_locked(job["download_id"], job)
                    return _public(job)
            download_id = "dl-" + secrets.token_hex(6)
            job = {
                "download_id": download_id,
                "repo_id": repo_id,
                "revision": revision,
                "patterns": list(patterns),
                "total": total_bytes,
                "completed": self._measure(cache, repo_id),
                "status": "running",
                "error": None,
                "started_at": time.time(),
                "finished_at": None,
                "rate_bps": None,
                "eta_s": None,
                "_cache": str(cache),
                "_samples": deque(maxlen=5),
            }
            self._jobs[download_id] = job
            try:
                self._spawn(download_id)
            except OSError as exc:
                # No process ran, so no job: left in the table it would read
                # `running` until the tick called it a failed download.
                del self._jobs[download_id]
                raise ValueError(f"cannot start the download worker: {exc}") from exc
            self._ensure_thread()
            return _public(job)

    def pause(self, download_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(download_id)
            if job is None:
                return None
            if job["status"] == "running":
                self._kill(download_id)
                job["status"] = "paused"
                _reset_rate(job)
            return _public(job)

    def resume(self, download_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(download_id)
            if job is None:
                return None
            return self._resume_locked(download_id, job)

    def cancel(self, download_id: str) -> bool:
        """Stop and forget. Never deletes blobs: that is Delete from disk."""
        with self._lock:
            if download_id not in self._jobs:
                return False
            self._kill(download_id)
            del self._jobs[download_id]
            return True

    def get(self, download_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(download_id)
            return _public(job) if job else None

    def list(self) -> list[dict]:
        now = time.time()
        with self._lock:
            for did, job in list(self._jobs.items()):
                if job["finished_at"] is not None and job["status"] == "done" \
                        and now - job["finished_at"] > _DONE_LINGER_S:
                    del self._jobs[did]
            return [_public(j) for j in sorted(self._jobs.values(), key=lambda j: j["started_at"])]

    def shutdown(self) -> None:
        self._stopping.set()
        with self._lock:
            for did in list(self._procs):
                self._kill(did, grace=0.5)

    def snapshot_path(
        self, repo_id: str, revision: str | None = None, filename: str | None = None
    ) -> Path | None:
        """The host path of a cached file (or the snapshot folder), or None.

        The hub library's own lookup first; the cache layout second, for a
        whole snapshot and for a library that answers None for a complete
        download.
        """
        cache = self._resolve_cache()
        if filename:
            try:
                from huggingface_hub import try_to_load_from_cache

                found = try_to_load_from_cache(
                    repo_id, filename, cache_dir=str(cache), revision=revision
                )
                if isinstance(found, str):
                    return Path(found)
            except Exception:  # noqa: BLE001 -- the walk below is the answer then
                log.debug("try_to_load_from_cache failed for %s", repo_id, exc_info=True)
        snapshot = _snapshot_dir(cache / modelcache.folder_for(repo_id), revision)
        if snapshot is None:
            return None
        target = snapshot / filename if filename else snapshot
        return target if target.exists() else None

    # -- internals (lock held) -----------------------------------------------

    def _resume_locked(self, download_id: str, job: dict) -> dict:
        if job["status"] in ("paused", "error"):
            job["status"] = "running"
            job["error"] = None
            job["finished_at"] = None
            _reset_rate(job)
            try:
                self._spawn(download_id)
            except OSError as exc:
                job["status"] = "error"
                job["error"] = str(exc)
                job["finished_at"] = time.time()
                return _public(job)
            self._ensure_thread()
        return _public(job)

    def _worker_env(self) -> dict[str, str]:
        if self._env is not None:
            return dict(self._env)
        return {k: v for k, v in os.environ.items() if k in WORKER_ENV_NAMES}

    def _worker_user(self, cache: Path) -> tuple[dict, dict[str, str]]:
        """``(Popen kwargs, env overrides)`` that run the worker as the cache's
        owner when this agent is root and the owner is not.

        The node container runs as root with the operator's cache mounted at
        its host path (install.sh), so a worker spawned as-is writes root-owned
        blobs into a folder the operator owns -- which the operator can then
        neither delete nor "Delete from disk" (seen 2026-12-04: five repos under
        ~/.cache/huggingface/hub owned by uid 0). The engine container already
        runs as that owner for the same reason (host.py); the worker follows,
        through the same `container.cache_owner`.

        The owner is read off the MOUNTED root (`hub/`'s parent), not `hub/`:
        install.sh only requires the root to exist, and a first download that
        created `hub/` as root would otherwise pin every later one to root.
        The identity change carries its environment with it: ``HOME`` and a
        default ``HF_HOME`` follow the owner, or the hub library would read
        root's ``~/.cache/huggingface/token`` as a uid that cannot open it.
        ``extra_groups=[]`` drops root's supplementary groups, which Popen
        keeps unless told otherwise.
        """
        if os.geteuid() != 0:
            return {}, {}
        root = cache.parent
        try:
            uid, gid = container.cache_owner(root)
        except OSError:
            return {}, {}
        if uid == 0:
            return {}, {}
        try:
            home = pwd.getpwuid(uid).pw_dir
        except KeyError:
            home = str(root)
        return (
            {"user": uid, "group": gid, "extra_groups": []},
            {"HOME": home, "HF_HOME": str(root)},
        )

    def _spawn(self, download_id: str) -> None:
        job = self._jobs[download_id]
        argv = [self._python, "-m", self._worker_module, "--repo", job["repo_id"],
                "--cache-dir", job["_cache"]]
        if job["revision"]:
            argv += ["--revision", job["revision"]]
        for p in job["patterns"]:
            argv += ["--pattern", p]
        env = self._worker_env()
        # The worker imports backend, so it needs the source root (derate/core/) on its path.
        root = str(Path(__file__).resolve().parents[3])
        env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        popen_kwargs, owner_env = self._worker_user(Path(job["_cache"]))
        if owner_env:
            # HOME is root's and must go; HF_HOME is kept when the node set it.
            env["HOME"] = owner_env["HOME"]
            env.setdefault("HF_HOME", owner_env["HF_HOME"])
        try:
            self._procs[download_id] = subprocess.Popen(
                argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, start_new_session=True, text=True,
                **popen_kwargs,
            )
        except PermissionError as exc:
            # Root without CAP_SETUID (a hardened node container): the drop
            # fails inside the child. Say who it tried to become; running as
            # root instead is the bug this exists to prevent.
            raise OSError(
                f"cannot run the download as uid {popen_kwargs.get('user')} "
                f"(the owner of {Path(job['_cache']).parent}): {exc}"
            ) from exc

    def _kill(self, download_id: str, grace: float = _TERM_GRACE_S) -> None:
        proc = self._procs.pop(download_id, None)
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        if proc.stderr:
            proc.stderr.close()

    @staticmethod
    def _measure(cache: Path, repo_id: str) -> int:
        return modelcache._blob_bytes(
            cache / modelcache.folder_for(repo_id), follow_symlinks=True
        )[0]

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="weights-poll", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stopping.wait(self._poll_s):
            self._fill_totals()
            if not self.tick():
                return

    def _fill_totals(self) -> None:
        """Ask the hub once, per job started without a total, what the files
        it will fetch add up to -- so the launch's progress line can carry a
        fraction and the screen a bar that fills. Off the lock: it is a
        network call, and a job polled while it runs still reports bytes."""
        with self._lock:
            pending = [
                (did, job["repo_id"], job["revision"], tuple(job["patterns"]))
                for did, job in self._jobs.items()
                if job["total"] is None and not job.get("_sized") and job["status"] == "running"
            ]
            for did, *_ in pending:
                self._jobs[did]["_sized"] = True
        for did, repo, revision, patterns in pending:
            total = hub_total(repo, revision, patterns)
            if total is None:
                continue
            with self._lock:
                job = self._jobs.get(did)
                if job is not None and job["total"] is None:
                    job["total"] = total

    def tick(self) -> bool:
        """One poll. True while anything is still running."""
        with self._lock:
            running = False
            for did, job in self._jobs.items():
                if job["status"] != "running":
                    continue
                job["completed"] = self._measure(Path(job["_cache"]), job["repo_id"])
                _sample_rate(job, time.time())
                proc = self._procs.get(did)
                code = proc.poll() if proc else 1
                if code is None:
                    running = True
                    continue
                err = proc.stderr.read() if proc and proc.stderr else ""
                if proc and proc.stderr:
                    proc.stderr.close()
                self._procs.pop(did, None)
                job["finished_at"] = time.time()
                if code == 0:
                    job["status"] = "done"
                else:
                    job["status"] = "error"
                    job["error"] = _worker_error(err, code)
            return running


def hub_total(repo_id: str, revision: str | None, patterns: tuple[str, ...] | list[str]) -> int | None:
    """Bytes of the files a download of *repo_id* will fetch: every sibling the
    hub lists with a size, narrowed by *patterns* (fnmatch, the way
    ``snapshot_download``'s ``allow_patterns`` narrows) and without the
    worker's duplicate folders (`prefetch_worker.wanted_bytes`). None when the hub
    cannot be asked -- offline, gated, a typo -- which leaves the job without a
    fraction rather than without a download."""
    try:
        from huggingface_hub import HfApi

        info = HfApi().model_info(repo_id, revision=revision or None, files_metadata=True)
    except Exception:  # noqa: BLE001 -- a progress nicety, never a failed download
        log.debug("could not size %s on the hub", repo_id, exc_info=True)
        return None
    from backend.models.deploy.prefetch_worker import wanted_bytes  # deferred: see _worker_error

    sizes = {s.rfilename: s.size for s in (info.siblings or []) if s.size}
    return wanted_bytes(sizes, patterns) or None


def _worker_error(stderr: str, code: int) -> str:
    # Deferred: `backend.models.deploy` loads the whole launcher behind this
    # one constant, and this module runs on every worker.
    from backend.models.deploy.prefetch_worker import ERROR_PREFIX

    line = next((ln for ln in (stderr or "").splitlines() if ln.startswith(ERROR_PREFIX)), None)
    return line[len(ERROR_PREFIX):] if line else f"the download process exited with status {code}"


def _snapshot_dir(folder: Path, revision: str | None) -> Path | None:
    snapshots = folder / "snapshots"
    if not snapshots.is_dir():
        return None
    ref = revision or "main"
    ref_file = folder / "refs" / ref
    if ref_file.is_file():
        commit = snapshots / ref_file.read_text(encoding="utf-8", errors="replace").strip()
        return commit if commit.is_dir() else None
    if (snapshots / ref).is_dir():
        return snapshots / ref
    return next((d for d in sorted(snapshots.iterdir()) if d.is_dir() and d.name.startswith(ref)), None)


def _reset_rate(job: dict) -> None:
    job["_samples"].clear()
    job["rate_bps"] = None
    job["eta_s"] = None


def _sample_rate(job: dict, now: float) -> None:
    """Rate over the last few polls; ETA from it. Null until two samples."""
    samples = job["_samples"]
    samples.append((now, job["completed"]))
    job["rate_bps"] = job["eta_s"] = None
    if len(samples) < 2:
        return
    (t0, b0), (t1, b1) = samples[0], samples[-1]
    if t1 <= t0 or b1 <= b0:
        return
    rate = (b1 - b0) / (t1 - t0)
    job["rate_bps"] = rate
    total = job["total"]
    if total and total > 0:
        job["eta_s"] = max(0.0, (total - job["completed"]) / rate)


def _public(job: dict) -> dict:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in job.items() if not k.startswith("_")}
