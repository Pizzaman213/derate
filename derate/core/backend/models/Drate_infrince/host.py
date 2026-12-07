"""The node side of the launcher: what a node agent does with a ``WorkloadStart``.

Everything is pure logic around the node's docker CLI seam
(``cluster/registry/dockercli.py``), so a test fakes the daemon with a
function and the two streaming commands with a ``popen`` factory.

* ``HostWorkloads`` -- the workload table. ``start`` is ``docker create`` plus
  ``docker start``; ``stop`` is ``docker stop`` plus ``docker rm``. Liveness
  is never polled: one ``docker events`` subscription updates the table and
  ``seed`` reads ``docker ps`` once per (re)connection, so ``GET
  /agent/workloads/{id}`` is a dictionary read. Each running rank has one
  ``docker logs -f`` follower feeding a 2000-line ring and a file under
  ``log_dir/<workload_id>/r<rank>.log``; the ring answers ``tail``, the file
  answers it after a restart, and ``follow`` streams new lines until the
  rank leaves ``running``.
* ``free_port`` -- the node answers which port it can bind, closing the gap
  where the coordinator handed out a port that a process on the serving node
  already held.
* ``local_interface_for`` -- the interface carrying this node's address,
  which ``start`` substitutes for ``${DERATE_NODE_IFACE}`` in the env.

The node's other two jobs are their own modules, for size: ``imagejobs.py``
(pull, presence, probe, cache prune) and ``weightjobs.py`` (downloads).

Nothing here scrubs a log line: the runtime's key travels in the env file and
never appears in argv, and the coordinator scrubs what it shows.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

from backend.cluster.registry.dockercli import DockerRunner, docker_binary, docker_reason, last_line
from backend.core.fsutil import harden_fd
from backend.core.netports import port_is_free

from . import container
from .command import (
    IFACE_SENTINEL,
    LABEL_EPHEMERAL,
    LABEL_RANK,
    LABEL_WORKLOAD,
    RUNNING_STATES,
    WorkloadStart,
)

log = logging.getLogger(__name__)

RING_LINES = 2000
LOG_ROTATE_BYTES = 10 * 1024 * 1024
FOLLOW_QUEUE = 1000
EVENTS_RETRY_S = 2.0
EVENTS_RETRY_MAX_S = 30.0
#: ``docker create`` pulls a missing image itself; a launch has pulled first,
#: but a daemon that is slow to unpack a layer must not read as a refusal.
CREATE_TIMEOUT_S = 120.0
STOP_GRACE_S = 10
PORT_WINDOW = 200
#: One field per tab, each label asked for by name: ``{{.Labels}}`` is a
#: comma-joined string and an engine_version may carry a comma.
_PS_FORMAT = "\t".join((
    "{{.Names}}", "{{.State}}", "{{.Status}}",
    '{{.Label "%s"}}' % LABEL_WORKLOAD, '{{.Label "%s"}}' % LABEL_RANK,
    '{{.Label "%s"}}' % LABEL_EPHEMERAL, "{{.ID}}",
))
_PS_STATES = {
    "running": "running", "paused": "running", "restarting": "running",
    "created": "created", "exited": "exited", "dead": "exited", "removing": "exited",
}

PopenFactory = Callable[[list[str]], "subprocess.Popen[str]"]


class HostError(RuntimeError):
    """A docker call that failed; the message is docker's own reason
    (``dockercli.docker_reason``)."""


def _docker_popen(args: list[str]) -> "subprocess.Popen[str]":
    """A streaming docker command (`events`, `logs -f`, `pull`): one text
    stream, stderr folded in, so a daemon error is the last line read."""
    return subprocess.Popen(
        [docker_binary(), *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", bufsize=1, start_new_session=True,
    )


def _end(proc) -> None:
    try:
        proc.kill()
    except (OSError, AttributeError):
        pass


def local_interface_for(address: str) -> str | None:
    """The interface carrying *address* on this host, or None.

    Read off the system rather than guessed, and it falls through rather than
    raising when the tool is absent -- the same rule the rest of the estate's
    host readers follow. None means "let NCCL choose", which is what happened
    before this existed and is not worse than it was.
    """
    try:
        out = subprocess.run(
            ["ip", "-o", "-4", "addr", "show"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[3].split("/")[0] == address:
            return parts[1]
    return None


@dataclass
class RankState:
    workload_id: str
    rank: int
    container: str
    state: str  # created | running | exited | removed
    exit_code: int | None = None
    started_at: float | None = None
    finished_at: float | None = None
    image_id: str | None = None
    ephemeral: bool = False
    #: docker's own id for THIS incarnation. The name is reused when a rank is
    #: started again after an exit, so the id is what an event is matched on.
    container_id: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)

    def owns(self, container_id: str | None) -> bool:
        """Whether an event about *container_id* is about this row."""
        return not container_id or self.container_id is None or container_id == self.container_id


class _RankLog:
    """One rank's lines: the ring, the file and the live subscribers."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.ring: deque[str] = deque(maxlen=RING_LINES)
        self._subscribers: list[queue.Queue] = []
        self._lock = threading.Lock()
        self._fh = None
        self._size = 0

    def append(self, line: str) -> None:
        with self._lock:
            self.ring.append(line)
            self._write(line)
            for q in self._subscribers:
                _put_drop_oldest(q, line)

    def end(self) -> None:
        """The follower stopped: close the file, wake every subscriber."""
        with self._lock:
            if self._fh is not None:
                self._fh.close()
                self._fh = None
            for q in self._subscribers:
                _put_drop_oldest(q, None)

    def _write(self, line: str) -> None:
        data = (line + "\n").encode("utf-8", "replace")
        try:
            if self._fh is not None and self._size + len(data) > LOG_ROTATE_BYTES:
                self._fh.close()
                self._fh = None
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))
            if self._fh is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                # Private to this user, like node.log: an engine's startup log
                # quotes its own argv and environment names.
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                harden_fd(fd, self.path)
                self._fh = os.fdopen(fd, "ab")
                self._size = self._fh.tell()
            self._fh.write(data)
            self._fh.flush()
            self._size += len(data)
        except OSError as exc:
            log.warning("could not write %s: %s", self.path, exc)
            self._fh = None

    def tail(self, n: int) -> list[str]:
        with self._lock:
            if self.ring:
                return list(self.ring)[-n:] if n else []
        return self._file_tail(n)

    def _file_tail(self, n: int) -> list[str]:
        lines: list[str] = []
        for path in (self.path.with_name(self.path.name + ".1"), self.path):
            try:
                lines += path.read_bytes().decode("utf-8", "replace").splitlines()
            except OSError:
                continue
        return lines[-n:] if n else []

    def subscribe(self, tail: int = 0) -> tuple[queue.Queue, list[str]]:
        """A queue of what comes next, and the last *tail* lines before it --
        taken under one lock, so nothing is missed or sent twice between them."""
        q: queue.Queue = queue.Queue(maxsize=FOLLOW_QUEUE)
        with self._lock:
            self._subscribers.append(q)
            before = list(self.ring)[-tail:] if tail and self.ring else []
        if tail and not before:
            before = self._file_tail(tail)
        return q, before

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)


def _put_drop_oldest(q: queue.Queue, item) -> None:
    while True:
        try:
            q.put_nowait(item)
            return
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass


#: What `docker start` says when a `--device` names a path the HOST does not
#: have (captured 2026-12-04: `error gathering device information while adding
#: custom device "/dev/x": no such file or directory`). Matched as a substring
#: of the daemon's line, and only for the InfiniBand device this module adds.
_MISSING_DEVICE = 'error gathering device information while adding custom device "/dev/infiniband"'


def _is_missing_device(stderr: str | None) -> bool:
    return _MISSING_DEVICE in (stderr or "")


def _exit_code(text: str | None) -> int | None:
    """``"137"`` from an event, ``"Exited (137) 2 seconds ago"`` from ps."""
    if not text:
        return None
    digits = text.strip()
    if digits.startswith("Exited ("):
        digits = digits[len("Exited ("):].split(")", 1)[0]
    return int(digits) if digits.lstrip("-").isdigit() else None


class HostWorkloads:
    def __init__(
        self,
        docker: DockerRunner,
        *,
        log_dir: Path,
        hf_cache_root: Path | None,
        journal: Callable[[str, dict], None],
        node_address: str | None = None,
        clock: Callable[[], float] = time.time,
        popen: PopenFactory | None = None,
        infiniband_device: Path = Path("/dev/infiniband"),
    ) -> None:
        self._docker = docker
        self._log_dir = Path(log_dir)
        self._hf_cache_root = Path(hf_cache_root) if hf_cache_root is not None else None
        self._journal = journal
        self._node_address = node_address
        self._clock = clock
        self._popen = popen or _docker_popen
        self._infiniband = infiniband_device
        #: Whether the DOCKER HOST has the device. The agent usually runs in a
        #: container that does not map it (install.sh, compose, the testbed),
        #: so its own `/dev` says nothing: a launch that trusted it ran NCCL
        #: over TCP on the management LAN (195 us per 8 KB all-reduce against
        #: 17 us over RoCE, measured 2026-12-04) with no warning anywhere. The
        #: daemon is asked instead, by the first `create` that names the
        #: device: a host without it refuses that create, which is the answer.
        self._host_has_infiniband: bool | None = True if infiniband_device.exists() else None
        self._lock = threading.Lock()
        #: One lock per ``workload_id:rank``, so two identical starts arriving
        #: together make one container and the second returns the first's row.
        self._key_locks: dict[str, threading.Lock] = {}
        self._ranks: dict[str, RankState] = {}
        self._logs: dict[str, _RankLog] = {}
        self._followers: dict[str, object] = {}
        self._events_proc = None
        self._events_thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._events_up = False
        self._seeded: bool | None = None
        self._reason = "the workload table has not been read yet"

    @staticmethod
    def key(workload_id: str, rank: int) -> str:
        return f"{workload_id}:{rank}"

    @property
    def hf_cache_root(self) -> Path | None:
        """The host directory mounted at ``/cache/huggingface``, or None."""
        return self._hf_cache_root

    # -- reads ---------------------------------------------------------------

    def all(self) -> list[RankState]:
        with self._lock:
            return sorted(self._ranks.values(), key=lambda r: (r.workload_id, r.rank))

    def ranks(self, workload_id: str) -> list[RankState]:
        return [r for r in self.all() if r.workload_id == workload_id]

    def rank(self, workload_id: str, rank: int) -> RankState | None:
        with self._lock:
            return self._ranks.get(self.key(workload_id, rank))

    def available(self) -> tuple[bool, str]:
        """Whether the table can be believed: the events stream is up, or the
        last seed read docker. False carries docker's own reason."""
        if self._events_up or self._seeded:
            return True, ""
        return False, self._reason

    # -- start / stop ----------------------------------------------------------

    def start(self, ws: WorkloadStart) -> RankState:
        key = self.key(ws.workload_id, ws.rank)
        with self._lock:
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            return self._start_locked(ws, key)

    def _start_locked(self, ws: WorkloadStart, key: str) -> RankState:
        with self._lock:
            row = self._ranks.get(key)
            if row is not None and row.state in RUNNING_STATES:
                return row
        root = self._hf_cache_root
        if ws.mount_hf_cache and (root is None or not root.is_dir()):
            raise HostError(
                f"the HuggingFace cache {root or '(unset)'} does not exist on this node; "
                "install.sh mounts it at the host path"
            )
        # Every container runs as a user, never as the daemon's root: with
        # the cache mounted, its owner (so the engine can write the compile
        # cache beside the weights); without one, this agent's own account.
        # An ephemeral collective worker used to run as root on the host
        # network for want of a mount to borrow a uid from. The download
        # worker (weightjobs.py) reads the same owner for the same reason.
        if root is not None and root.is_dir():
            uid_gid = container.cache_owner(root)
        else:
            uid_gid = (os.getuid(), os.getgid())
        extra: dict[str, str] = {}
        for name, value in ws.env:
            if value == IFACE_SENTINEL:
                iface = local_interface_for(self._node_address or "")
                if iface is None:
                    raise HostError(
                        f"no interface on this node carries {self._node_address or '(no address)'}, "
                        f"so {name} cannot be filled in"
                    )
                extra[name] = iface
        if row is not None and row.state == "exited":
            self._remove(row.container)
        name = container.container_name(ws.workload_id, ws.rank)
        made, started = self._create_and_start(ws, name, uid_gid, extra)
        if not made.ok:
            raise HostError(docker_reason(made))
        cid = made.stdout.strip() or None
        with self._lock:
            row = self._ranks.get(key)
            if row is None:
                row = self._ranks[key] = RankState(ws.workload_id, ws.rank, name, "created")
            row.container_id, row.state, row.exit_code = cid, "created", None
            row.started_at, row.finished_at, row.ephemeral = None, None, ws.ephemeral
        if not started.ok:
            self._remove(name)
            with self._lock:
                if self._ranks.get(key) is row:
                    self._ranks.pop(key)
            raise HostError(docker_reason(started))
        now = self._clock()
        image_id = self._image_id(name)
        with self._lock:
            # An engine that died before this line ran has already been marked
            # exited by its own `die` event; do not call it running again.
            if row.state == "created":
                row.state = "running"
            row.started_at = row.started_at or now
            row.image_id = image_id
        self._follow(row, from_start=True)
        return row

    def _create_and_start(self, ws: WorkloadStart, name: str, uid_gid: tuple[int, int], extra):
        """`docker create` then `docker start`, naming /dev/infiniband until the
        daemon has said whether the host has one. Docker checks a `--device`
        at START, not at create (`error gathering device information while
        adding custom device "/dev/infiniband": no such file or directory`),
        so a host without it is learned from the first start, the container is
        remade without the device, and the answer is kept."""
        want = self._host_has_infiniband is not False
        made = self._docker(
            container.create_args(ws, hf_cache_root=self._hf_cache_root, uid_gid=uid_gid, infiniband=want),
            input=container.env_file(ws, extra), timeout=CREATE_TIMEOUT_S,
        )
        if not made.ok:
            return made, made
        started = self._docker(["start", name])
        if started.ok:
            if want and self._host_has_infiniband is None:
                self._host_has_infiniband = True
            return made, started
        if want and self._host_has_infiniband is None and _is_missing_device(started.stderr):
            self._host_has_infiniband = False
            self._remove(name)
            made = self._docker(
                container.create_args(ws, hf_cache_root=self._hf_cache_root, uid_gid=uid_gid, infiniband=False),
                input=container.env_file(ws, extra), timeout=CREATE_TIMEOUT_S,
            )
            if not made.ok:
                return made, made
            started = self._docker(["start", name])
        return made, started

    def stop(self, workload_id: str, *, grace_s: int = STOP_GRACE_S) -> list[RankState]:
        """Stop and remove every rank of *workload_id*. Idempotent: a container
        docker no longer knows is ``removed``, never an error. Logs stay."""
        out = []
        for row in self.ranks(workload_id):
            if row.state in RUNNING_STATES:
                self._docker(["stop", "-t", str(grace_s), row.container], timeout=grace_s + 15)
                probe = self._docker(["inspect", "--format", "{{.State.ExitCode}}", row.container])
                if probe.ok:
                    row.exit_code = _exit_code(probe.stdout)
            self._remove(row.container)
            with self._lock:
                row.state = "removed"
                row.finished_at = row.finished_at or self._clock()
                self._ranks.pop(self.key(row.workload_id, row.rank), None)
                follower = self._followers.pop(self.key(row.workload_id, row.rank), None)
            if follower is not None:
                _end(follower[1])
            out.append(row)
        return out

    def _remove(self, name: str) -> None:
        res = self._docker(["rm", "-f", name])
        if not res.ok and "No such container" not in res.stderr:
            raise HostError(last_line(res))

    def _image_id(self, name: str) -> str | None:
        res = self._docker(["inspect", "--format", "{{.Image}}", name])
        return res.stdout.strip() or None if res.ok else None

    def command(self, workload_id: str, rank: int) -> list[str]:
        """The container's entrypoint and command, as docker holds them."""
        row = self.rank(workload_id, rank)
        if row is None:
            raise KeyError(workload_id)
        res = self._docker(
            ["inspect", "--format", "{{json .Config.Entrypoint}} {{json .Config.Cmd}}", row.container]
        )
        if not res.ok:
            raise HostError(last_line(res))
        decoder, text, out, pos = json.JSONDecoder(), res.stdout.strip(), [], 0
        while pos < len(text):
            value, pos = decoder.raw_decode(text, pos)
            out += [str(t) for t in (value or [])]
            while pos < len(text) and text[pos].isspace():
                pos += 1
        return out

    # -- seed and events ---------------------------------------------------------

    def seed(self) -> bool:
        """Read ``docker ps -a`` into the table. At boot and after every events
        reconnection, never on a request path. True when docker answered."""
        res = self._docker(
            ["ps", "-a", "--no-trunc", "--filter", f"label={LABEL_WORKLOAD}", "--format", _PS_FORMAT]
        )
        if not res.ok:
            self._seeded, self._reason = False, last_line(res)
            return False
        seen: dict[str, RankState] = {}
        for line in res.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 7 or not parts[3] or not parts[4].isdigit():
                continue
            name, state, status, wid, rank, ephemeral, cid = parts
            row = RankState(
                wid, int(rank), name, _PS_STATES.get(state, "exited"),
                exit_code=_exit_code(status) if state in ("exited", "dead") else None,
                ephemeral=ephemeral == "1", container_id=cid or None,
            )
            seen[self.key(wid, row.rank)] = row
        with self._lock:
            for key in [k for k in self._ranks if k not in seen]:
                self._ranks.pop(key)
            for key, row in seen.items():
                known = self._ranks.get(key)
                if known is None:
                    self._ranks[key] = row
                elif known.state != row.state or not known.owns(row.container_id):
                    known.state, known.exit_code = row.state, row.exit_code
                    known.container_id = row.container_id
                    known.finished_at = known.finished_at or self._clock()
            running = [r for r in self._ranks.values() if r.state == "running"]
        self._seeded = True
        for row in running:
            self._follow(row, from_start=False)
        return True

    def run_events(self) -> None:
        """Seed, then follow ``docker events`` on a daemon thread for the life
        of the process; a dropped stream is re-seeded and re-opened after
        ``EVENTS_RETRY_S``, backing off to ``EVENTS_RETRY_MAX_S``."""
        if self._events_thread is not None and self._events_thread.is_alive():
            return
        self._stopping.clear()
        self._events_thread = threading.Thread(
            target=self._events_loop, name="docker-events", daemon=True
        )
        self._events_thread.start()

    def stop_events(self) -> None:
        self._stopping.set()
        if self._events_proc is not None:
            _end(self._events_proc)
        with self._lock:
            followers = [proc for _, proc in self._followers.values()]
            self._followers.clear()
        for proc in followers:
            _end(proc)
        if self._events_thread is not None:
            self._events_thread.join(timeout=5.0)

    def _events_loop(self) -> None:
        delay = EVENTS_RETRY_S
        while not self._stopping.is_set():
            self.seed()
            try:
                proc = self._popen(
                    ["events", "--filter", f"label={LABEL_WORKLOAD}", "--format", "{{json .}}"]
                )
            except OSError as exc:
                self._events_up, self._reason = False, str(exc)
                if self._stopping.wait(delay):
                    return
                delay = min(delay * 2, EVENTS_RETRY_MAX_S)
                continue
            self._events_proc = proc
            self._events_up = True
            opened = time.monotonic()
            last = ""
            for line in proc.stdout:
                if self._stopping.is_set():
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    last = line
                    continue
                self._apply_event(event)
            _end(proc)
            proc.wait()
            self._events_up = False
            self._reason = last or f"docker events exited {proc.returncode}"
            if time.monotonic() - opened >= EVENTS_RETRY_MAX_S:
                delay = EVENTS_RETRY_S
            if self._stopping.wait(delay):
                return
            delay = min(delay * 2, EVENTS_RETRY_MAX_S)

    def _apply_event(self, event: dict) -> None:
        if not isinstance(event, dict) or event.get("Type") != "container":
            return
        status = event.get("Action") or event.get("status")
        actor = event.get("Actor") or {}
        attrs, cid = actor.get("Attributes") or {}, actor.get("ID") or None
        wid, rank = attrs.get(LABEL_WORKLOAD), attrs.get(LABEL_RANK)
        if not wid or not isinstance(rank, str) or not rank.isdigit():
            return
        name = attrs.get("name") or container.container_name(wid, int(rank))
        key, now, follow = self.key(wid, int(rank)), self._clock(), False
        with self._lock:
            row = self._ranks.get(key)
            fresh = row is None or (not row.owns(cid) and row.state in ("exited", "removed"))
            if status == "create" and fresh:
                row = self._ranks[key] = RankState(
                    wid, int(rank), name, "created",
                    ephemeral=attrs.get(LABEL_EPHEMERAL) == "1", container_id=cid,
                )
            elif status == "start":
                if fresh:
                    row = self._ranks[key] = RankState(
                        wid, int(rank), name, "running",
                        ephemeral=attrs.get(LABEL_EPHEMERAL) == "1", container_id=cid,
                    )
                row.container_id = cid or row.container_id
                row.state, row.exit_code, row.finished_at = "running", None, None
                row.started_at = row.started_at or now
                follow = True
            elif status == "die" and row is not None and row.owns(cid) and row.state != "removed":
                row.state, row.exit_code = "exited", _exit_code(attrs.get("exitCode"))
                row.finished_at = now
            elif status == "destroy" and row is not None and row.owns(cid):
                row.state, row.finished_at = "removed", row.finished_at or now
                self._ranks.pop(key, None)
                self._followers.pop(key, None)
            else:
                return
        if follow:
            self._follow(row, from_start=True)
        self._journal(
            "workload_" + status,
            {"workload_id": wid, "rank": int(rank), "container": name, "exit_code": row.exit_code},
        )

    # -- logs ----------------------------------------------------------------

    def _log_path(self, workload_id: str, rank: int) -> Path:
        return self._log_dir / workload_id / f"r{rank}.log"

    def _log(self, workload_id: str, rank: int) -> _RankLog:
        key = self.key(workload_id, rank)
        with self._lock:
            rl = self._logs.get(key)
            if rl is None:
                rl = self._logs[key] = _RankLog(self._log_path(workload_id, rank))
            return rl

    def _follow(self, row: RankState, *, from_start: bool) -> None:
        """One ``docker logs -f`` per running rank. ``from_start`` reads the
        container's whole log (it has just started, nothing is recorded yet);
        a re-follow after a restart takes only what comes next. A follower
        still reading a previous incarnation of the same name is replaced."""
        key = self.key(row.workload_id, row.rank)
        rl = self._log(row.workload_id, row.rank)
        stale = None
        with self._lock:
            live = self._followers.get(key)
            if live is not None and live[1].poll() is None:
                if live[0] == row.container_id:
                    return
                stale = live[1]
            # The incarnation is named by id, not by name: `docker logs -f`
            # accepts either and the id cannot be reused.
            target = row.container_id or row.container
            try:
                proc = self._popen(["logs", "-f", "--tail", "all" if from_start else "0", target])
            except OSError as exc:
                log.warning("cannot follow %s: %s", row.container, exc)
                return
            self._followers[key] = (row.container_id, proc)
        if stale is not None:
            _end(stale)
        threading.Thread(
            target=self._pump, args=(key, proc, rl), name=f"logs-{row.container}", daemon=True
        ).start()

    def _pump(self, key: str, proc, rl: _RankLog) -> None:
        for line in proc.stdout:
            rl.append(line.rstrip("\r\n"))
        proc.wait()
        with self._lock:
            live = self._followers.get(key)
            if live is not None and live[1] is proc:
                self._followers.pop(key)
        rl.end()

    def tail(self, workload_id: str, rank: int, n: int) -> list[str]:
        with self._lock:
            rl = self._logs.get(self.key(workload_id, rank))
        # A rank this process never followed is read off its file without
        # registering it, so a read of an unknown id leaves nothing behind.
        return (rl or _RankLog(self._log_path(workload_id, rank))).tail(max(0, n))

    def follow(self, workload_id: str, rank: int, *, tail: int = 0) -> Iterator[str]:
        """The last *tail* lines, then new ones as they arrive, ending once the
        rank is no longer running. A rank this process does not know is read
        off its file, if there is one, without registering a log for it."""
        if self.rank(workload_id, rank) is None:
            yield from self.tail(workload_id, rank, tail)
            return
        rl = self._log(workload_id, rank)
        q, before = rl.subscribe(tail=max(0, tail))
        try:
            yield from before
            while True:
                row = self.rank(workload_id, rank)
                running = row is not None and row.state in RUNNING_STATES
                try:
                    item = q.get(timeout=1.0)
                except queue.Empty:
                    if not running:
                        return
                    continue
                if item is None:
                    return
                yield item
        finally:
            rl.unsubscribe(q)


def free_port(
    start: int, *, count: int = 1, is_free: Callable[[int], bool] = port_is_free
) -> int:
    """The first ``p >= start`` within ``PORT_WINDOW`` such that ``p .. p+count-1``
    are all free on this node. ``HostError`` when none is."""
    for p in range(start, start + PORT_WINDOW):
        if p + count - 1 > 65535:
            break
        if all(is_free(q) for q in range(p, p + count)):
            return p
    raise HostError(f"no {count} consecutive free ports in {start}..{start + PORT_WINDOW - 1} on this node")
