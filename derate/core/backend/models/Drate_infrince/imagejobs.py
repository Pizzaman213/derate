"""Images on this node: pull, presence, a probe inside one, and the cache prune.

One pull job per reference: a second request for an image already being
pulled joins the running job rather than starting a second ``docker pull``.
Progress is read off docker's own lines (``Pulling fs layer``, ``Pull
complete``, ``Already exists``) and is layers, not bytes, because that is
what the CLI says. ``probe`` is the ``python3 -c`` the resolver's image probe
and the flag catalogue run, moved behind the agent so an image is asked on
the machine that holds it. ``prune_runtime_cache`` removes the compile caches
of engine versions a pin change no longer keeps.
"""

from __future__ import annotations

import json
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from backend.cluster.registry.dockercli import DockerRunner, last_line

from .command import IMAGE_REF_RE
from .engines import RUNTIME_CACHE_DIR
from .host import HostError, PopenFactory, _docker_popen

PROBE_OUTPUT_MAX = 64 * 1024
#: How long a finished pull job stays readable.
IMAGE_JOB_LINGER_S = 600.0
#: Every probe container carries this label, so a daemon can be swept of the
#: ones a crashed agent left (``docker ps -a --filter label=io.derate.probe``).
LABEL_PROBE = "io.derate.probe"
#: A probe runs a fixed script and needs none of what a workload needs: no
#: privilege escalation, no raw sockets.
PROBE_HARDENING: tuple[str, ...] = (
    "--security-opt", "no-new-privileges",
    "--cap-drop", "NET_RAW",
)


class ImageJobs:
    """Image pulls, presence, a probe inside an image, and the cache prune."""

    def __init__(
        self, docker: DockerRunner, *, popen: PopenFactory | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._docker = docker
        self._popen = popen or _docker_popen
        self._clock = clock
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}

    def pull(self, ref: str) -> str:
        """Start (or join) the pull of *ref*; the job id."""
        if not IMAGE_REF_RE.match(ref):
            raise ValueError(f"image {ref!r} is not a docker image reference.")
        with self._lock:
            self._expire()
            for job in self._jobs.values():
                if job["image"] == ref and job["state"] == "running":
                    return job["job_id"]
            job_id = "pj-" + secrets.token_hex(6)
            job = {
                "job_id": job_id, "state": "running", "image": ref,
                "layers_total": 0, "layers_done": 0, "error": None,
                "started_at": self._clock(), "finished_at": None, "_layers": set(),
            }
            self._jobs[job_id] = job
        threading.Thread(target=self._run_pull, args=(job,), name=f"pull-{job_id}", daemon=True).start()
        return job_id

    def _run_pull(self, job: dict) -> None:
        last = ""
        try:
            proc = self._popen(["pull", job["image"]])
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                last = line
                layer, _, step = line.partition(": ")
                with self._lock:
                    if step == "Pulling fs layer":
                        job["_layers"].add(layer)
                        job["layers_total"] = len(job["_layers"])
                    elif step in ("Pull complete", "Already exists"):
                        job["_layers"].add(layer)
                        job["layers_total"] = len(job["_layers"])
                        job["layers_done"] += 1
            code = proc.wait()
        except OSError as exc:
            code, last = 127, str(exc)
        with self._lock:
            job["finished_at"] = self._clock()
            if code == 0:
                job["state"] = "done"
            else:
                job["state"], job["error"] = "error", last or f"docker pull exited {code}"

    def _expire(self) -> None:
        now = self._clock()
        for job_id, job in list(self._jobs.items()):
            if job["finished_at"] is not None and now - job["finished_at"] > IMAGE_JOB_LINGER_S:
                del self._jobs[job_id]

    def job(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return {k: v for k, v in job.items() if not k.startswith("_")} if job else None

    def present(self, refs: list[str]) -> dict[str, dict]:
        """``ref -> {present, image_id, digest}`` in one ``docker image inspect``.
        docker exits 1 when any ref is missing and still prints the found ones,
        in order; the missing ones are the refs its stderr names."""
        refs = [r for r in refs if IMAGE_REF_RE.match(r)]
        out = {r: {"present": False, "image_id": None, "digest": None} for r in refs}
        if not refs:
            return out
        res = self._docker(["image", "inspect", "--format", "{{.Id}} {{json .RepoDigests}}", *refs])
        if res.returncode == 127 or res.timed_out:
            raise HostError(last_line(res))
        missing = {
            line.split("No such image: ", 1)[1].strip()
            for line in res.stderr.splitlines() if "No such image: " in line
        }
        found = [r for r in refs if r not in missing]
        for ref, line in zip(found, res.stdout.splitlines()):
            image_id, _, digests = line.strip().partition(" ")
            try:
                parsed = json.loads(digests or "null") or []
            except ValueError:
                parsed = []
            digest = parsed[0].split("@", 1)[1] if parsed and "@" in parsed[0] else None
            out[ref] = {"present": True, "image_id": image_id or None, "digest": digest}
        return out

    def probe(
        self,
        image: str,
        script: str | None,
        *,
        gpus: bool,
        timeout_s: float,
        entrypoint: str | None = None,
        args: tuple[str, ...] | list[str] = (),
    ) -> tuple[int, str, str]:
        """``python3 -c script`` inside *image* -- or, given *entrypoint*,
        ``<entrypoint> <args...>`` (how llama-server's ``--version`` is read,
        there being no python in that image). stdout and stderr each capped.

        The container is named and labelled, and removed by hand after a
        timeout: ``--rm`` only fires when the process exits, so a probe that
        hung would otherwise stay up holding ``--gpus all`` until someone
        noticed. The same ``rm -f`` runs after any failure, where docker may
        or may not have got as far as removing it."""
        if not IMAGE_REF_RE.match(image):
            raise ValueError(f"image {image!r} is not a docker image reference.")
        if entrypoint is None:
            entrypoint, tail = "python3", ["-c", script or ""]
        else:
            tail = list(args)
        name = "derate-probe-" + secrets.token_hex(6)
        docker_args = [
            "run", "--rm", "--name", name, "--label", f"{LABEL_PROBE}=1", *PROBE_HARDENING,
            *(["--gpus", "all"] if gpus else []), "--entrypoint", entrypoint, image, *tail,
        ]
        res = self._docker(docker_args, timeout=timeout_s)
        if res.timed_out or res.returncode != 0:
            self._docker(["rm", "-f", name])
        if res.timed_out:
            return -1, res.stdout[:PROBE_OUTPUT_MAX], f"the probe did not finish within {timeout_s:.0f}s"
        return res.returncode, res.stdout[:PROBE_OUTPUT_MAX], res.stderr[:PROBE_OUTPUT_MAX]

    @staticmethod
    def prune_runtime_cache(
        engine: str, keep_versions: list[str], *, hf_cache_root: Path | None
    ) -> dict[str, object]:
        """Remove ``derate-runtime-cache/<engine>/<v>`` for every *v* not kept:
        ``{"removed": [v, ...], "failed": {v: reason}}``. A tree this process
        cannot delete (a root-owned file an engine wrote as another uid) is
        reported, never counted as gone."""
        out: dict[str, object] = {"removed": [], "failed": {}}
        if hf_cache_root is None:
            return out
        root = Path(hf_cache_root) / Path(RUNTIME_CACHE_DIR).name / engine
        if not root.is_dir():
            return out
        removed: list[str] = out["removed"]  # type: ignore[assignment]
        failed: dict[str, str] = out["failed"]  # type: ignore[assignment]
        for entry in sorted(root.iterdir()):
            if not entry.is_dir() or entry.name in keep_versions:
                continue
            try:
                shutil.rmtree(entry)
            except OSError as exc:
                failed[entry.name] = f"{exc.strerror or exc}: {exc.filename or entry}"
                continue
            removed.append(entry.name)
        return out
