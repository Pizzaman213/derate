"""The ``docker create`` for one ``WorkloadStart``. Pure: no docker, no disk.

What sparkrun's rootless branch gave a launch, reproduced and read off a live
container (``docker inspect`` on a running one: ``HOME=/tmp``, user
``1000:1000``, one bind mount at ``/cache/huggingface``, ``--ipc host``,
``--network host``, ``IPC_LOCK``, ``memlock`` and ``stack`` ulimits, the
InfiniBand device), with three deliberate differences:

* no ``--rm``: the exit code and the last log lines have to survive the
  engine's death, and the node removes the container itself after a stop or a
  post-mortem;
* no ``--pid host``: nothing here reads the host's process table from inside;
* no ``--privileged``, ever.

The engine is PID 1 (``--entrypoint argv[0]``): no ``sleep infinity`` and no
``docker exec``, so a dead engine is a ``die`` event rather than a container
that reports "running" for half an hour.

The environment goes through ``--env-file /dev/stdin`` and never the command
line: the runtime's API key rides in it, so it is absent from the docker
CLI's own argv (``ps`` on the node), from ``docker inspect``'s ``Config.Cmd``
and from the agent's ``GET .../command``. It is not hidden from the daemon --
``Config.Env`` in ``docker inspect`` carries it for anyone holding the
socket, as it must for the process to receive it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from .command import WorkloadStart

#: Where the host's HuggingFace cache appears inside every container.
HF_CACHE_MOUNT = "/cache/huggingface"

CONTAINER_NAME_RE = re.compile(r"^derate-(dw-[0-9a-f]{12})-r([0-9]+)$")

#: In every container, mounted cache or not.
BASE_ENV: tuple[tuple[str, str], ...] = (
    ("HOME", "/tmp"),
    ("PYTHONUNBUFFERED", "1"),
    ("TQDM_POSITION", "-1"),
)
#: Only with the cache mounted: the node downloaded the weights already, and
#: a container that could reach the hub would try to on every startup.
CACHE_ENV: tuple[tuple[str, str], ...] = (
    ("HF_HOME", HF_CACHE_MOUNT),
    ("HF_HUB_OFFLINE", "1"),
    ("TRANSFORMERS_OFFLINE", "1"),
)
#: The confinement and the limits NCCL and the engines need. Not a knob.
#: ``NET_RAW`` goes because nothing an engine does needs raw sockets and the
#: container is on the host network -- the same drop the apps runner makes.
HARDENING: tuple[str, ...] = (
    "--cap-add", "IPC_LOCK",
    "--cap-drop", "NET_RAW",
    "--security-opt", "no-new-privileges",
    "--ulimit", "memlock=-1:-1",
    "--ulimit", "stack=67108864",
)


def container_name(workload_id: str, rank: int) -> str:
    return f"derate-{workload_id}-r{rank}"


def cache_owner(root: Path) -> tuple[int, int]:
    """``(uid, gid)`` of the HuggingFace cache folder: the identity anything
    that writes into it runs as -- the engine container (`host.py`, via
    ``--user``) and the download worker (`weightjobs.py`, via Popen's
    ``user=``). One reading, so the two cannot disagree about whose files
    the blobs and the compile cache are."""
    st = root.stat()
    return st.st_uid, st.st_gid


def create_args(
    start: WorkloadStart,
    *,
    hf_cache_root: Path | None,
    uid_gid: tuple[int, int] | None,
    infiniband: bool,
) -> list[str]:
    """The argument list after ``docker`` for ``create``, in a fixed order."""
    if start.mount_hf_cache and hf_cache_root is None:
        raise ValueError("mount_hf_cache needs the node's HuggingFace cache path.")
    args = ["create", "--name", container_name(start.workload_id, start.rank)]
    for key, value in start.labels():
        args += ["--label", f"{key}={value}"]
    args += [
        "--network", "host",
        "--ipc", "host",
        "--shm-size", start.shm_size,
        "--restart", "no",
    ]
    if start.needs_gpu:
        if start.gpu_ids is None:
            args += ["--gpus", "all"]
        else:
            # docker's own quoting: the token carries the double quotes.
            args += ["--gpus", '"device=' + ",".join(str(g) for g in start.gpu_ids) + '"']
    if infiniband:
        args += ["--device", "/dev/infiniband"]
    args += list(HARDENING)
    if uid_gid is not None:
        args += ["--user", f"{uid_gid[0]}:{uid_gid[1]}"]
    if start.mount_hf_cache:
        args += ["-v", f"{hf_cache_root}:{HF_CACHE_MOUNT}"]
    args += ["--env-file", "/dev/stdin"]
    args += ["--entrypoint", start.argv[0], start.image, *start.argv[1:]]
    return args


def env_file(start: WorkloadStart, extra_env: Mapping[str, str] | None = None) -> bytes:
    """``NAME=value`` lines, sorted by name, later sources winning: the base
    set, the cache set when mounted, ``PATH`` when the engine needs one, the
    start's own variables, then *extra_env* (the node's substitutions)."""
    merged: dict[str, str] = dict(BASE_ENV)
    if start.mount_hf_cache:
        merged.update(CACHE_ENV)
    if start.path_env is not None:
        merged["PATH"] = start.path_env
    merged.update(start.env)
    merged.update(extra_env or {})
    return "".join(f"{name}={merged[name]}\n" for name in sorted(merged)).encode("utf-8")
