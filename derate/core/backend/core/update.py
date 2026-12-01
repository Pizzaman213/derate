"""Which release channel this node follows, and how to move it forward.

The channel is not stored anywhere: it is the image this node was installed
from. ``ghcr.io/pizzaman213/derate/node`` is built from ``main`` and
``.../node-dev`` from ``dev`` (``.github/workflows/publish-image.yml``), and
``install.sh`` passes the image in as ``DERATE_IMAGE``. A node installed before
that variable existed has no way to say, and reports ``unknown`` rather than
guessing -- a wrong channel would pull the wrong branch's build.

**Pulling is not enough.** ``docker restart`` reuses the image ID the container
was created from, so ``pull`` then ``restart`` changes nothing. An update has
to recreate the container, and a container cannot remove itself and start its
successor, so ``apply`` hands the swap to a short-lived helper container that
outlives the old one. The new container's arguments are read from ``docker
inspect`` of the old one, so whatever install.sh gave it -- mounts, GPU, env,
restart policy -- carries over without this module knowing the list.

Every reader is best-effort and never raises: no docker, no socket, a timeout
all read as "could not find out".
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import threading
from dataclasses import dataclass

from backend.core import version

log = logging.getLogger(__name__)

IMAGE_ENV_VAR = "DERATE_IMAGE"
#: install.sh stamps this label on the container it creates.
NODE_LABEL = "io.derate.node"
CHANNEL_MAIN, CHANNEL_DEV, CHANNEL_UNKNOWN = "main", "dev", "unknown"
# The same two names live in install.sh (IMAGE, IMAGE_REPOS) and
# .github/workflows/publish-image.yml; change them together.
CHANNEL_REPOS = {
    CHANNEL_MAIN: "ghcr.io/pizzaman213/derate/node",
    CHANNEL_DEV: "ghcr.io/pizzaman213/derate/node-dev",
}
_DOCKER_TIMEOUT_S = 15.0
#: A pull is a network transfer of a multi-GB image.
_PULL_TIMEOUT_S = 1800.0


def _repo(image: str) -> str:
    """``repo`` of ``repo[:tag][@digest]``, tolerating a registry port."""
    image = image.split("@", 1)[0]
    head, _, tail = image.rpartition(":")
    return head if head and "/" not in tail else image


def channel(image: str | None = None) -> str:
    """``main``, ``dev`` or ``unknown`` for an image reference."""
    image = (os.environ.get(IMAGE_ENV_VAR, "") if image is None else image).strip()
    if not image:
        return CHANNEL_UNKNOWN
    repo = _repo(image).lower()
    for name, known in CHANNEL_REPOS.items():
        if repo == known:
            return name
    return CHANNEL_UNKNOWN


def tracking_image(image: str | None = None) -> str:
    """The moving tag this node follows: its repo at ``:latest``.

    A digest-pinned install (``--digest``) is pinned on purpose; following
    ``:latest`` from there is the update, and the UI says so.
    """
    image = (os.environ.get(IMAGE_ENV_VAR, "") if image is None else image).strip()
    return f"{_repo(image).lower()}:latest" if image else ""


def _docker(*args: str, timeout: float = _DOCKER_TIMEOUT_S) -> str | None:
    try:
        proc = subprocess.run(
            [shutil.which("docker") or "docker", *args], capture_output=True, text=True,
            timeout=timeout, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        log.debug("docker %s failed: %s", args, exc)
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _local_digest(image: str) -> str:
    out = _docker("image", "inspect", "--format", "{{json .RepoDigests}}", image)
    try:
        digests = json.loads(out or "[]") or []
    except ValueError:
        return ""
    want = _repo(image)
    for d in digests:
        if isinstance(d, str) and d.startswith(want.lower() + "@"):
            return d.split("@", 1)[1]
    return ""


def _remote_digest(image: str) -> str:
    out = _docker("buildx", "imagetools", "inspect", image,
                  "--format", "{{.Manifest.Digest}}")
    return out if out and out.startswith("sha256:") else ""


@dataclass(frozen=True)
class UpdateStatus:
    channel: str
    image: str
    tracking: str
    build: str
    installed_digest: str
    latest_digest: str
    #: True / False when both digests are known, None when they are not.
    update_available: bool | None
    can_apply: bool
    reason: str


def status() -> UpdateStatus:
    image = os.environ.get(IMAGE_ENV_VAR, "").strip()
    ch = channel(image)
    tracking = tracking_image(image) if ch != CHANNEL_UNKNOWN else ""
    installed = _local_digest(tracking) if tracking else ""
    latest = _remote_digest(tracking) if tracking else ""
    available = (installed != latest) if installed and latest else None
    if ch == CHANNEL_UNKNOWN:
        reason = ("This node does not know which image it came from. Re-run "
                  "install.sh once (it now records it); until then update by "
                  "re-running the installer.")
    elif _docker("version", "--format", "{{.Server.Version}}") is None:
        reason = "No docker daemon is reachable from this node, so it cannot update itself."
    else:
        reason = ""
    return UpdateStatus(ch, image, tracking, version.build_id(), installed,
                        latest, available, not reason, reason)


#: Env the IMAGE owns or that this update replaces. Carrying the old values
#: forward would pin the new container to the old build (DERATE_BUILD is read
#: before anything else by version.build_id) and the old digest.
#: ``docker inspect``'s ``Config.Env`` includes what the old IMAGE baked in, not
#: only what install.sh passed, so a path the Dockerfile sets is image-owned too:
#: forwarding DERATE_UI_DIR pinned a new image to the old one's layout, and the
#: 2026-11-30 move of the UI to /opt/derate/derate/core/frontend/dist turned that into a
#: node with no UI after every update. install.sh never sets it.
_IMAGE_OWNED_ENV = ("DERATE_BUILD=", "DERATE_IMAGE=", "DERATE_IMAGE_DIGEST=", "DERATE_UI_DIR=")
DOCKER_SOCKET = "/var/run/docker.sock"


def recreate_argv(inspect: dict, new_image: str) -> list[str]:
    """The ``docker run`` that rebuilds this container on ``new_image``.

    Preserves exactly what install.sh sets: host network, ``--pid``, restart
    policy, ``--gpus all``, bind mounts, the node label, and its ``DERATE_*`` /
    ``HF_HOME`` env. A flag install.sh does not set (``--cap-add``, ``--device``,
    ``--shm-size``, ``-p``...) is NOT carried, so a hand-started node that uses
    one must be re-installed rather than updated. Keep this in step with
    install.sh's ``docker run`` assembly.
    """
    host = inspect.get("HostConfig") or {}
    cfg = inspect.get("Config") or {}
    name = (inspect.get("Name") or "/derate").lstrip("/")
    argv = ["run", "-d", "--name", name]
    argv += ["--network", host.get("NetworkMode") or "host"]
    if host.get("PidMode"):
        argv += ["--pid", host["PidMode"]]
    if host.get("IpcMode") and host["IpcMode"] not in ("", "private", "shareable"):
        argv += ["--ipc", host["IpcMode"]]
    policy = (host.get("RestartPolicy") or {}).get("Name")
    if policy:
        argv += ["--restart", policy]
    if host.get("DeviceRequests"):
        argv += ["--gpus", "all"]
    for bind in host.get("Binds") or []:
        argv += ["-v", bind]
    for label, value in (cfg.get("Labels") or {}).items():
        if label == NODE_LABEL:
            argv += ["--label", f"{label}={value}"]
    for env in cfg.get("Env") or []:
        if not isinstance(env, str) or env.startswith(_IMAGE_OWNED_ENV):
            continue
        if env.startswith("DERATE_") or env.startswith("HF_HOME="):
            argv += ["-e", env]
    return argv + ["-e", f"{IMAGE_ENV_VAR}={new_image}", new_image]


def docker_socket_source(inspect: dict) -> str:
    """The HOST path of the socket this node was given (rootless Docker keeps
    it under XDG_RUNTIME_DIR, and install.sh mounts whichever it found)."""
    for bind in (inspect.get("HostConfig") or {}).get("Binds") or []:
        parts = bind.split(":")
        if len(parts) >= 2 and parts[1] == DOCKER_SOCKET:
            return parts[0]
    return DOCKER_SOCKET


def swap_script(name: str, run: list[str]) -> str:
    """Stop the old container, start the new one, and put the old one back if
    the new one does not start. Host-network ports mean both cannot run at once,
    so the old one is stopped and renamed (not removed) until the new one is up."""
    n, old = shlex.quote(name), shlex.quote(name + "-old")
    cmd = " ".join(shlex.quote(a) for a in run)
    return (
        f"sleep 3; docker rm -f {old} >/dev/null 2>&1; "
        f"docker stop {n} && docker rename {n} {old} || exit 1; "
        f"if {cmd}; then docker rm {old}; "
        f"else docker rename {old} {n}; docker start {n}; exit 1; fi"
    )


def _own_container() -> dict | None:
    cid = _docker("ps", "-q", "--filter", f"label={NODE_LABEL}")
    first = (cid or "").split()
    if len(first) != 1:  # none, or ambiguous: never guess which one to replace
        return None
    out = _docker("inspect", first[0])
    try:
        return json.loads(out or "[]")[0]
    except (ValueError, IndexError):
        return None


def apply() -> tuple[bool, str]:
    """Pull the channel's image and hand the swap to a helper. Returns
    (started, message). The helper outlives this process: it stops the old
    container, runs the new one, rolls back if that fails, and removes itself."""
    st = status()
    if not st.can_apply:
        return False, st.reason
    me = _own_container()
    if me is None:
        return False, "Could not identify this node's container (expected exactly one labelled io.derate.node)."
    if _docker("pull", st.tracking, timeout=_PULL_TIMEOUT_S) is None:
        return False, f"docker pull {st.tracking} failed."
    # Bare `docker`: this runs inside the helper container, where the host's
    # absolute path to the binary does not exist.
    run = ["docker", *recreate_argv(me, st.tracking)]
    name = (me.get("Name") or "/derate").lstrip("/")
    sock = docker_socket_source(me)
    helper = _docker(
        "run", "-d", "--rm", "--network", "host",
        "-v", f"{sock}:{DOCKER_SOCKET}",
        "--entrypoint", "sh", st.tracking, "-c", swap_script(name, run),
    )
    if helper is None:
        return False, "Pulled the image but could not start the helper that swaps the container."
    return True, "Updating: this node restarts in a few seconds."


# --- background apply -------------------------------------------------------
# A pull is minutes, so the route answers 202 and the screen reads this state,
# the same shape as POST /api/links/tune. A local "pressed" flag in the UI
# would clear immediately and invite a second press.
_lock = threading.Lock()
_state: dict = {"applying": False, "message": ""}


def progress() -> dict:
    with _lock:
        return dict(_state)


def start_apply() -> bool:
    """Begin an update in the background; False if one is already running."""
    with _lock:
        if _state["applying"]:
            return False
        _state.update(applying=True, message="Pulling the image...")

    def run() -> None:
        try:
            ok, msg = apply()
        except Exception as exc:  # noqa: BLE001 -- surfaced on screen, not lost
            ok, msg = False, f"Update failed: {exc}"
        with _lock:
            # On success the node is about to be replaced; keep "applying" so
            # the button stays disabled until the new process answers.
            _state.update(applying=ok, message=msg)

    threading.Thread(target=run, name="derate-update", daemon=True).start()
    return True
