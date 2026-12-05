"""The launcher's node side, against a scripted docker.

``FakeDocker`` answers the CLI calls ``host.py`` makes (create, start, stop,
rm, inspect, ps, image inspect, run) and records every argv; ``FakePopen``
stands in for the two streaming commands (``events``, ``logs -f``, ``pull``)
with a queue a test feeds lines into. Nothing here touches a daemon.
``WeightJobs`` has its own module, ``test_Drate_infrince_weights.py``.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path

import pytest

from backend.cluster.links.runner import CommandResult
from backend.models.Drate_infrince import container, host as hostmod
from backend.models.Drate_infrince.command import IFACE_SENTINEL, WorkloadStart
from backend.models.Drate_infrince.host import HostError, HostWorkloads, free_port
from backend.models.Drate_infrince.imagejobs import ImageJobs

WID = "dw-0123456789ab"
CACHE = Path("/home/u/.cache/huggingface")


def _ok(args, stdout="", stderr=""):
    return CommandResult(("docker", *args), 0, stdout, stderr, 0.0)


def _fail(args, stderr, code=1):
    return CommandResult(("docker", *args), code, "", stderr, 0.0)


class FakeDocker:
    """A daemon in a dict: containers by name, images by reference."""

    def __init__(self, host_devices: tuple[str, ...] = ()):
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.containers: dict[str, dict] = {}
        self.images: dict[str, tuple[str, list[str]]] = {}
        self.fail: dict[str, str] = {}
        self.probe_out = ("probe-out\n", "")
        #: Devices the HOST has. Docker checks a `--device` at start, not at
        #: create, which is the order the agent's own detection relies on.
        self.host_devices = set(host_devices)

    def of(self, verb: str) -> list[list[str]]:
        return [a for a, _ in self.calls if a[0] == verb]

    def __call__(self, args, *, timeout=30.0, input=None):
        args = list(args)
        self.calls.append((args, input))
        verb = args[0]
        if verb in self.fail:
            return _fail(args, self.fail[verb])
        if verb == "create":
            name = args[args.index("--name") + 1]
            if name in self.containers:
                return _fail(args, f"Conflict. The container name \"/{name}\" is already in use")
            labels = dict(a.split("=", 1) for a in args[args.index("--label") + 1::2]
                          if "=" in a and a.startswith("io.derate."))
            devices = [args[i + 1] for i, a in enumerate(args) if a == "--device"]
            self.containers[name] = {"state": "created", "exit": None, "labels": labels,
                                     "entrypoint": args[args.index("--entrypoint") + 1],
                                     "cmd": args[args.index("--entrypoint") + 3:],
                                     "devices": devices,
                                     "id": f"cid{len(self.calls)}"}
            return _ok(args, self.containers[name]["id"] + "\n")
        if verb in ("start", "stop", "rm", "inspect"):
            name = args[-1]
            c = self.containers.get(name)
            if c is None:
                return _fail(args, f"Error response from daemon: No such container: {name}")
            if verb == "start":
                missing = [d for d in c["devices"] if d not in self.host_devices]
                if missing:
                    return _fail(args, "Error response from daemon: error gathering device "
                                 f"information while adding custom device \"{missing[0]}\": "
                                 f"no such file or directory\nfailed to start containers: {name}")
                c["state"] = "running"
            elif verb == "stop":
                c["state"], c["exit"] = "exited", 0
            elif verb == "rm":
                del self.containers[name]
            else:
                fmt = args[2]
                if "ExitCode" in fmt:
                    return _ok(args, f"{c['exit'] or 0}\n")
                if "Entrypoint" in fmt:
                    return _ok(args, json.dumps([c["entrypoint"]]) + " " + json.dumps(c["cmd"]) + "\n")
                return _ok(args, "sha256:imageid\n")
            return _ok(args, name + "\n")
        if verb == "ps":
            lines = []
            for name, c in self.containers.items():
                status = f"Exited ({c['exit']}) 1 second ago" if c["state"] == "exited" else "Up 1 second"
                lab = c["labels"]
                lines.append("\t".join((name, c["state"], status, lab.get("io.derate.workload", ""),
                                        lab.get("io.derate.rank", ""), lab.get("io.derate.ephemeral", ""),
                                        c.get("id", ""))))
            return _ok(args, "".join(line + "\n" for line in lines))
        if verb == "image":
            refs = args[4:]
            out, err = [], []
            for ref in refs:
                if ref in self.images:
                    image_id, digests = self.images[ref]
                    out.append(f"{image_id} {json.dumps(digests)}")
                else:
                    err.append(f"Error response from daemon: No such image: {ref}")
            return CommandResult(("docker", *args), 1 if err else 0, "".join(o + "\n" for o in out),
                                 "".join(e + "\n" for e in err), 0.0)
        if verb == "run":
            return _ok(args, *self.probe_out)
        return _fail(args, f"fake docker: unknown verb {verb}")


class FakeProc:
    """A streaming process whose stdout is a queue a test feeds."""

    def __init__(self, args):
        self.args = args
        self._q: queue.Queue = queue.Queue()
        self.returncode = None
        self.stdout = self

    def feed(self, *lines: str) -> None:
        for line in lines:
            self._q.put(line + "\n")

    def close(self, code: int = 0) -> None:
        if self.returncode is None:
            self.returncode = code
        self._q.put(None)

    def __iter__(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            yield item

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode if self.returncode is not None else 0

    def kill(self):
        self.close(-9)


class FakePopen:
    def __init__(self):
        self.procs: list[FakeProc] = []

    def __call__(self, args):
        proc = FakeProc(list(args))
        self.procs.append(proc)
        return proc

    def of(self, verb: str) -> list[FakeProc]:
        return [p for p in self.procs if p.args[0] == verb]

    def last(self, verb: str) -> FakeProc:
        procs = self.of(verb)
        assert procs, f"no {verb} process was opened"
        return procs[-1]


def vllm_start(**over) -> WorkloadStart:
    fields = dict(
        workload_id=WID, deployment_id="dep-1", rank=0, engine="vllm", engine_version="0.11.0",
        image="ghcr.io/pizzaman213/derate/vllm-audio:latest",
        argv=("vllm", "serve", "Qwen/Qwen3-4B", "--port", "8100"),
        env=(("VLLM_API_KEY", "s3cret"), ("VLLM_CACHE_ROOT", "/cache/huggingface/derate-runtime-cache/vllm/0.11.0")),
        gpu_ids=(0, 2), needs_gpu=True, shm_size="32g", mount_hf_cache=True, port=8100,
        path_env=None, ephemeral=False,
    )
    fields.update(over)
    return WorkloadStart(**fields)


def make_host(tmp_path, docker=None, popen=None, **kw) -> tuple[HostWorkloads, FakeDocker, FakePopen]:
    docker = docker or FakeDocker()
    popen = popen or FakePopen()
    cache = tmp_path / "hf"
    cache.mkdir(exist_ok=True)
    events: list = []
    h = HostWorkloads(
        docker, log_dir=tmp_path / "logs", hf_cache_root=kw.pop("hf_cache_root", cache),
        journal=lambda kind, d: events.append((kind, d)), node_address="10.0.0.12",
        popen=popen, infiniband_device=tmp_path / "no-infiniband", **kw,
    )
    h.journaled = events  # type: ignore[attr-defined]
    return h, docker, popen


def _wait(pred, timeout=5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


# -- container.py ------------------------------------------------------------


def test_the_create_argv_for_a_vllm_start_is_pinned():
    args = container.create_args(vllm_start(), hf_cache_root=CACHE, uid_gid=(1000, 1000), infiniband=True)
    assert args == [
        "create", "--name", "derate-dw-0123456789ab-r0",
        "--label", "io.derate.workload=dw-0123456789ab",
        "--label", "io.derate.deployment=dep-1",
        "--label", "io.derate.rank=0",
        "--label", "io.derate.engine=vllm",
        "--label", "io.derate.engine_version=0.11.0",
        "--network", "host", "--ipc", "host", "--shm-size", "32g", "--restart", "no",
        "--gpus", '"device=0,2"',
        "--device", "/dev/infiniband",
        "--cap-add", "IPC_LOCK", "--cap-drop", "NET_RAW", "--security-opt", "no-new-privileges",
        "--ulimit", "memlock=-1:-1", "--ulimit", "stack=67108864",
        "--user", "1000:1000",
        "-v", "/home/u/.cache/huggingface:/cache/huggingface",
        "--env-file", "/dev/stdin",
        "--entrypoint", "vllm", "ghcr.io/pizzaman213/derate/vllm-audio:latest",
        "serve", "Qwen/Qwen3-4B", "--port", "8100",
    ]
    assert "--rm" not in args and "--pid" not in args and "--privileged" not in args


def test_an_ephemeral_cpu_start_has_no_gpu_no_mount_and_the_label():
    ws = vllm_start(engine="", engine_version="", gpu_ids=None, needs_gpu=False,
                    mount_hf_cache=False, ephemeral=True, path_env="/app:/usr/bin")
    args = container.create_args(ws, hf_cache_root=None, uid_gid=None, infiniband=False)
    assert "--gpus" not in args and "-v" not in args and "--user" not in args
    assert "io.derate.ephemeral=1" in args and args[args.index("io.derate.ephemeral=1") - 1] == "--label"
    # The uid is the node's decision, not the mount's: given one, it is passed
    # with or without a cache.
    args = container.create_args(ws, hf_cache_root=None, uid_gid=(1000, 1000), infiniband=False)
    assert args[args.index("--user") + 1] == "1000:1000" and "-v" not in args
    ws_all = vllm_start(gpu_ids=None)
    args = container.create_args(ws_all, hf_cache_root=CACHE, uid_gid=None, infiniband=False)
    assert args[args.index("--gpus") + 1] == "all"


def test_the_env_file_is_sorted_and_offline_only_with_the_mount():
    assert container.env_file(vllm_start()) == (
        b"HF_HOME=/cache/huggingface\nHF_HUB_OFFLINE=1\nHOME=/tmp\nPYTHONUNBUFFERED=1\n"
        b"TQDM_POSITION=-1\nTRANSFORMERS_OFFLINE=1\nVLLM_API_KEY=s3cret\n"
        b"VLLM_CACHE_ROOT=/cache/huggingface/derate-runtime-cache/vllm/0.11.0\n"
    )
    without = container.env_file(vllm_start(mount_hf_cache=False, path_env="/app:/usr/bin"),
                                 {"VLLM_API_KEY": "later-wins"})
    assert b"HF_HUB_OFFLINE" not in without and b"HF_HOME" not in without
    assert b"PATH=/app:/usr/bin\n" in without and b"VLLM_API_KEY=later-wins\n" in without


# -- command.py --------------------------------------------------------------


@pytest.mark.parametrize("over, says", [
    ({"workload_id": "x"}, "workload_id"),
    ({"env": [["path", "/x"]]}, "env name"),
    ({"env": [["NCCL_DEBUG", "a\nb"]]}, "line break"),
    ({"shm_size": "32gb"}, "shm_size"),
    ({"deployment_id": "../etc"}, "deployment_id"),
    ({"deployment_id": ""}, "deployment_id"),
    ({"engine": "ollama"}, "engine"),
    ({"image": "-bad"}, "image"),
    ({"argv": []}, "argv"),
    ({"port": 80}, "port"),
    ({"rank": -1}, "rank"),
])
def test_from_dict_refuses_and_names_the_field(over, says):
    body = {**vllm_start().to_dict(), **over}
    with pytest.raises(ValueError, match=says):
        WorkloadStart.from_dict(body)


def test_to_dict_round_trips_and_labels_are_derived():
    ws = vllm_start(ephemeral=True)
    assert WorkloadStart.from_dict(json.loads(json.dumps(ws.to_dict()))) == ws
    assert [k for k, _ in ws.labels()] == [
        "io.derate.workload", "io.derate.deployment", "io.derate.rank",
        "io.derate.engine", "io.derate.engine_version", "io.derate.ephemeral",
    ]
    with pytest.raises(ValueError, match="JSON object"):
        WorkloadStart.from_dict([])


# -- HostWorkloads -----------------------------------------------------------


def test_start_twice_is_one_container_and_the_env_goes_through_stdin(tmp_path):
    h, docker, popen = make_host(tmp_path)
    first = h.start(vllm_start())
    second = h.start(vllm_start())
    assert first is second and first.state == "running"
    # The agent's own /dev has no InfiniBand, so the daemon was asked: the first
    # create named the device, the host refused the start, and the container
    # was remade without it. One container, two creates.
    creates = [(a, i) for a, i in docker.calls if a[0] == "create"]
    assert len(creates) == 2 and len(docker.of("start")) == 2
    assert "--device" in creates[0][0] and "--device" not in creates[1][0]
    argv, stdin = creates[1]
    assert "s3cret" not in " ".join(argv) and b"VLLM_API_KEY=s3cret\n" in stdin
    assert first.image_id == "sha256:imageid" and first.container == "derate-dw-0123456789ab-r0"
    assert popen.last("logs").args == ["logs", "-f", "--tail", "all", first.container_id]
    assert first.container_id == docker.containers[first.container]["id"]
    # Learned once: the next start goes straight to no device.
    h.start(vllm_start(workload_id="dw-0123456789ac"))
    assert "--device" not in docker.of("create")[-1] and len(docker.of("create")) == 3
    h.stop_events()


def test_a_host_with_infiniband_keeps_the_device_on_every_start(tmp_path):
    h, docker, _ = make_host(tmp_path, docker=FakeDocker(host_devices=("/dev/infiniband",)))
    first = h.start(vllm_start())
    assert first.state == "running"
    h.start(vllm_start(workload_id="dw-0123456789ac"))
    creates = docker.of("create")
    assert len(creates) == 2 and all("/dev/infiniband" in c for c in creates)
    assert all(c["devices"] == ["/dev/infiniband"] for c in docker.containers.values())
    h.stop_events()


def test_a_missing_cache_refuses_before_docker_is_asked(tmp_path):
    h, docker, _ = make_host(tmp_path, hf_cache_root=tmp_path / "nowhere")
    with pytest.raises(HostError, match="does not exist on this node; install.sh mounts it"):
        h.start(vllm_start())
    assert docker.calls == []
    h2, docker2, _ = make_host(tmp_path, hf_cache_root=None)
    with pytest.raises(HostError, match="install.sh"):
        h2.start(vllm_start())


def test_a_failed_start_removes_the_container_and_raises_dockers_reason(tmp_path):
    h, docker, _ = make_host(tmp_path)
    docker.fail["start"] = "Error response from daemon: could not select device driver"
    with pytest.raises(HostError, match="could not select device driver"):
        h.start(vllm_start())
    assert docker.of("rm") == [["rm", "-f", "derate-dw-0123456789ab-r0"]]
    assert h.ranks(WID) == []
    # The two-line failure: docker's epilogue names the container, which the
    # caller knows; the reason is the first line and is what is kept.
    docker.fail["start"] = (
        'Error response from daemon: failed to create task for container: failed to create shim '
        'task: OCI runtime create failed: runc create failed: unable to start container process: '
        'exec: "--privileged": executable file not found in $PATH: unknown\n'
        "Error: failed to start containers: derate-dw-0123456789ab-r0"
    )
    with pytest.raises(HostError) as said:
        h.start(vllm_start())
    assert 'exec: "--privileged": executable file not found in $PATH' in str(said.value)
    assert "failed to start containers" not in str(said.value)
    assert not str(said.value).startswith("Error response from daemon")


def test_docker_reason_keeps_the_sentence_and_drops_the_epilogue():
    from backend.cluster.registry.dockercli import docker_reason

    two_lines = _fail(["start", "x"], (
        'Error response from daemon: failed to create task for container: exec: "--privileged": '
        'executable file not found in $PATH: unknown\nError: failed to start containers: x'
    ))
    assert docker_reason(two_lines) == (
        'failed to create task for container: exec: "--privileged": executable file not found in $PATH: unknown'
    )
    one_line = _fail(["start", "x"], "Error response from daemon: could not select device driver")
    assert docker_reason(one_line) == "could not select device driver"
    # Two different reasons: both, first then last.
    both = _fail(["create"], "first thing went wrong\nthen a second thing\nError: failed to start containers: x")
    assert docker_reason(both) == "first thing went wrong (then a second thing)"
    # Nothing but the epilogue, nothing at all, a timeout, no binary: last_line's own sentences.
    assert docker_reason(_fail(["start", "x"], "Error: failed to start containers: x")) == "Error: failed to start containers: x"
    assert docker_reason(_fail(["start", "x"], "", code=2)) == "docker exited 2."
    assert docker_reason(CommandResult(("docker",), -1, "", "timed out", 1.0, True)) == "docker did not answer in time."
    assert "not installed" in docker_reason(_fail(["start"], "x", code=127))
    assert len(docker_reason(_fail(["start"], "y" * 1000))) == 300


def test_every_start_runs_as_a_user_never_as_root(tmp_path):
    """The cache's owner when the node has a cache, else this agent's own
    account: an ephemeral collective worker used to run as root on the host
    network because it mounted nothing to borrow a uid from."""
    import os

    h, docker, _ = make_host(tmp_path)
    cache = tmp_path / "hf"
    st = cache.stat()
    h.start(vllm_start(mount_hf_cache=False, ephemeral=True, engine="", engine_version=""))
    argv = docker.of("create")[0]
    assert argv[argv.index("--user") + 1] == f"{st.st_uid}:{st.st_gid}" and "-v" not in argv
    h.stop_events()
    bare, docker2, _ = make_host(tmp_path, hf_cache_root=None)
    bare.start(vllm_start(mount_hf_cache=False, ephemeral=True, engine="", engine_version=""))
    argv = docker2.of("create")[0]
    assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    bare.stop_events()


def test_concurrent_identical_starts_make_one_container(tmp_path):
    """Four identical POSTs used to be one 202 and three 409 `name already in
    use`: every caller passed the table check before any had created. The
    per-key lock serialises check-create-start, so the rest get the row."""
    h, docker, _ = make_host(tmp_path, docker=FakeDocker(host_devices=("/dev/infiniband",)))
    gate = threading.Barrier(4)
    rows: list = []
    errors: list = []

    def go():
        gate.wait()
        try:
            rows.append(h.start(vllm_start()))
        except HostError as exc:
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert errors == [] and len(rows) == 4 and all(r is rows[0] for r in rows)
    # A host that has the device, so the one create is the lock's doing and
    # not the learn-once remake the test above pins.
    assert len(docker.of("create")) == 1 and len(docker.of("start")) == 1
    h.stop_events()


def test_the_interface_sentinel_is_substituted_on_the_node(tmp_path, monkeypatch):
    monkeypatch.setattr(hostmod, "local_interface_for", lambda addr: "enP7s7" if addr == "10.0.0.12" else None)
    h, docker, _ = make_host(tmp_path)
    h.start(vllm_start(env=(("NCCL_SOCKET_IFNAME", IFACE_SENTINEL), ("GLOO_SOCKET_IFNAME", IFACE_SENTINEL))))
    stdin = docker.calls[0][1]
    assert b"NCCL_SOCKET_IFNAME=enP7s7\n" in stdin and b"GLOO_SOCKET_IFNAME=enP7s7\n" in stdin
    assert IFACE_SENTINEL.encode() not in stdin
    h.stop_events()
    monkeypatch.setattr(hostmod, "local_interface_for", lambda addr: None)
    h2, docker2, _ = make_host(tmp_path)
    with pytest.raises(HostError, match="no interface on this node carries 10.0.0.12"):
        h2.start(vllm_start(env=(("NCCL_SOCKET_IFNAME", IFACE_SENTINEL),)))
    assert docker2.of("create") == []


def test_stop_on_an_unknown_id_is_empty_and_stop_is_idempotent(tmp_path):
    h, docker, popen = make_host(tmp_path)
    assert h.stop("dw-ffffffffffff") == []
    h.start(vllm_start())
    popen.last("logs").feed("line one")
    ranks = h.stop(WID, grace_s=3)
    assert [r.state for r in ranks] == ["removed"] and ranks[0].exit_code == 0
    assert docker.of("stop") == [["stop", "-t", "3", "derate-dw-0123456789ab-r0"]]
    assert h.ranks(WID) == [] and h.stop(WID) == []
    # The logs stayed on disk.
    assert _wait(lambda: (tmp_path / "logs" / WID / "r0.log").exists())
    assert "line one" in (tmp_path / "logs" / WID / "r0.log").read_text()


def test_a_die_event_flips_the_row_to_exited_with_its_code(tmp_path):
    h, docker, popen = make_host(tmp_path)
    row = h.start(vllm_start())
    h.run_events()
    assert _wait(lambda: popen.of("events"))
    events = popen.last("events")
    assert events.args[:3] == ["events", "--filter", "label=io.derate.workload"]
    assert h.available() == (True, "")
    def die(cid: str, code: str) -> str:
        return json.dumps({
            "Type": "container", "Action": "die",
            "Actor": {"ID": cid, "Attributes": {
                "exitCode": code, "name": row.container,
                "io.derate.workload": WID, "io.derate.rank": "0"}},
            "time": 1700000000,
        })

    # A `die` from a previous container of the same name (rm'd and recreated)
    # must not touch the incarnation that is running now.
    events.feed(die("stale-id", "1"))
    events.feed(die(row.container_id, "137"))
    assert _wait(lambda: h.rank(WID, 0).state == "exited")
    assert h.rank(WID, 0).exit_code == 137 and h.rank(WID, 0).finished_at is not None
    assert not any(k == "workload_die" and d["exit_code"] == 1 for k, d in h.journaled)
    assert ("workload_die", {"workload_id": WID, "rank": 0, "container": row.container, "exit_code": 137}) in h.journaled
    # A destroy drops the row; a stop afterwards is a no-op.
    events.feed(json.dumps({"Type": "container", "Action": "destroy", "Actor": {"Attributes": {
        "name": row.container, "io.derate.workload": WID, "io.derate.rank": "0"}}}))
    assert _wait(lambda: h.rank(WID, 0) is None)
    h.stop_events()
    assert events.returncode == -9


def test_seed_reads_ps_and_follows_running_rows(tmp_path):
    docker = FakeDocker()
    docker.containers["derate-dw-aaaaaaaaaaaa-r0"] = {
        "state": "running", "exit": None, "entrypoint": "vllm", "cmd": [], "id": "cid-a",
        "labels": {"io.derate.workload": "dw-aaaaaaaaaaaa", "io.derate.rank": "0"}}
    docker.containers["derate-dw-bbbbbbbbbbbb-r1"] = {
        "state": "exited", "exit": 137, "entrypoint": "sh", "cmd": [],
        "labels": {"io.derate.workload": "dw-bbbbbbbbbbbb", "io.derate.rank": "1",
                   "io.derate.ephemeral": "1"}}
    h, _, popen = make_host(tmp_path, docker=docker)
    assert h.available() == (False, "the workload table has not been read yet")
    assert h.seed() is True
    rows = {(r.workload_id, r.rank): r for r in h.all()}
    assert rows[("dw-aaaaaaaaaaaa", 0)].state == "running"
    dead = rows[("dw-bbbbbbbbbbbb", 1)]
    assert dead.state == "exited" and dead.exit_code == 137 and dead.ephemeral is True
    assert dead.started_at is None  # unknown stays unknown
    assert popen.last("logs").args == ["logs", "-f", "--tail", "0", "cid-a"]
    assert rows[("dw-aaaaaaaaaaaa", 0)].container_id == "cid-a"
    assert h.available() == (True, "")
    docker.fail["ps"] = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"
    h2, _, _ = make_host(tmp_path, docker=docker)
    assert h2.seed() is False
    assert h2.available() == (False, "Cannot connect to the Docker daemon at unix:///var/run/docker.sock")
    h.stop_events()


def test_tail_reads_the_ring_and_falls_back_to_the_file(tmp_path):
    h, _, popen = make_host(tmp_path)
    h.start(vllm_start())
    popen.last("logs").feed("INFO one", "INFO two", "INFO three")
    assert _wait(lambda: h.tail(WID, 0, 10) == ["INFO one", "INFO two", "INFO three"])
    assert h.tail(WID, 0, 2) == ["INFO two", "INFO three"]
    h._logs[h.key(WID, 0)].ring.clear()  # as after a restart of the agent
    assert h.tail(WID, 0, 10) == ["INFO one", "INFO two", "INFO three"]
    fresh, _, _ = make_host(tmp_path)
    assert fresh.tail(WID, 0, 2) == ["INFO two", "INFO three"]
    assert fresh.tail("dw-ffffffffffff", 0, 5) == []
    h.stop_events()


def test_follow_yields_the_tail_then_new_lines_and_ends_on_exit(tmp_path):
    h, _, popen = make_host(tmp_path)
    row = h.start(vllm_start())
    logs = popen.last("logs")
    logs.feed("before")
    assert _wait(lambda: h.tail(WID, 0, 1) == ["before"])
    got: list[str] = []

    def consume():
        got.extend(h.follow(WID, 0, tail=5))

    t = threading.Thread(target=consume, daemon=True)
    t.start()
    logs.feed("after")
    assert _wait(lambda: got == ["before", "after"])
    h._apply_event({"Type": "container", "Action": "die", "Actor": {"Attributes": {
        "exitCode": "0", "name": row.container, "io.derate.workload": WID, "io.derate.rank": "0"}}})
    logs.close(0)
    t.join(timeout=5)
    assert not t.is_alive() and got == ["before", "after"]
    h.stop_events()


def test_command_reads_entrypoint_and_cmd_from_inspect(tmp_path):
    h, docker, _ = make_host(tmp_path)
    h.start(vllm_start())
    assert h.command(WID, 0) == ["vllm", "serve", "Qwen/Qwen3-4B", "--port", "8100"]
    with pytest.raises(KeyError):
        h.command("dw-ffffffffffff", 0)
    h.stop_events()


def test_the_log_file_rotates_at_the_cap_and_is_private(tmp_path, monkeypatch):
    monkeypatch.setattr(hostmod, "LOG_ROTATE_BYTES", 40)
    rl = hostmod._RankLog(tmp_path / "w" / "r0.log")
    for i in range(10):
        rl.append(f"line {i} xxxxxxxxxx")
    rl.end()
    assert (tmp_path / "w" / "r0.log.1").exists()
    assert len((tmp_path / "w" / "r0.log").read_bytes()) <= 40
    assert rl.tail(3) == ["line 7 xxxxxxxxxx", "line 8 xxxxxxxxxx", "line 9 xxxxxxxxxx"]
    # 0600, like node.log: the file quotes the engine's argv and env names.
    for name in ("r0.log", "r0.log.1"):
        assert oct((tmp_path / "w" / name).stat().st_mode & 0o777) == "0o600", name


# -- free_port -----------------------------------------------------------------


def test_free_port_skips_a_bound_port_and_wants_the_whole_run():
    assert free_port(8100, is_free=lambda p: p != 8100) == 8101
    assert free_port(8100, count=3, is_free=lambda p: p not in (8101, 8105)) == 8102
    with pytest.raises(HostError, match="no 1 consecutive free ports in 9000..9199"):
        free_port(9000, is_free=lambda p: False)


# -- ImageJobs -----------------------------------------------------------------


def test_present_parses_found_and_missing_refs_in_one_call():
    docker = FakeDocker()
    docker.images["alpine:3"] = ("sha256:aaa", ["alpine@sha256:00bf"])
    docker.images["vllm/vllm-openai:latest"] = ("sha256:bbb", [])
    jobs = ImageJobs(docker)
    out = jobs.present(["nosuch:1", "alpine:3", "vllm/vllm-openai:latest", "bad ref"])
    assert out == {
        "nosuch:1": {"present": False, "image_id": None, "digest": None},
        "alpine:3": {"present": True, "image_id": "sha256:aaa", "digest": "sha256:00bf"},
        "vllm/vllm-openai:latest": {"present": True, "image_id": "sha256:bbb", "digest": None},
    }
    assert len(docker.of("image")) == 1
    assert jobs.present([]) == {}


def test_pull_is_one_job_per_reference_and_counts_layers():
    docker, popen = FakeDocker(), FakePopen()
    jobs = ImageJobs(docker, popen=popen)
    with pytest.raises(ValueError, match="image reference"):
        jobs.pull("-x")
    job_id = jobs.pull("alpine:3")
    assert job_id.startswith("pj-") and jobs.pull("alpine:3") == job_id
    assert _wait(lambda: popen.of("pull"))
    proc = popen.last("pull")
    proc.feed("3: Pulling from library/alpine", "aaa: Pulling fs layer", "bbb: Pulling fs layer",
              "aaa: Pull complete", "ccc: Already exists")
    assert _wait(lambda: jobs.job(job_id)["layers_done"] == 2)
    assert jobs.job(job_id)["layers_total"] == 3 and jobs.job(job_id)["state"] == "running"
    proc.feed("Status: Downloaded newer image for alpine:3")
    proc.close(0)
    assert _wait(lambda: jobs.job(job_id)["state"] == "done")
    assert jobs.job("pj-nope") is None
    failed = jobs.pull("ghcr.io/nope/x:1")
    assert failed != job_id
    assert _wait(lambda: len(popen.of("pull")) == 2)
    popen.last("pull").feed("Error response from daemon: manifest unknown")
    popen.last("pull").close(1)
    assert _wait(lambda: jobs.job(failed)["state"] == "error")
    assert jobs.job(failed)["error"] == "Error response from daemon: manifest unknown"


def test_probe_runs_a_named_hardened_container_and_removes_it_on_timeout(tmp_path):
    docker = FakeDocker()
    jobs = ImageJobs(docker)
    assert jobs.probe("img:1", "print(1)", gpus=True, timeout_s=5) == (0, "probe-out\n", "")
    run = docker.of("run")[0]
    name = run[run.index("--name") + 1]
    assert name.startswith("derate-probe-") and len(name) == len("derate-probe-") + 12
    assert run == [
        "run", "--rm", "--name", name, "--label", "io.derate.probe=1",
        "--security-opt", "no-new-privileges", "--cap-drop", "NET_RAW",
        "--gpus", "all", "--entrypoint", "python3", "img:1", "-c", "print(1)",
    ]
    assert docker.of("rm") == []  # a clean exit: --rm did its job
    # An image with no python in it (llama.cpp) is asked through its own program.
    jobs.probe("img:1", None, gpus=False, timeout_s=5, entrypoint="llama-server", args=["--version"])
    assert docker.of("run")[-1][-4:] == ["--entrypoint", "llama-server", "img:1", "--version"]
    assert "--gpus" not in docker.of("run")[-1]

    # A probe that hangs: `--rm` never fires, so the container (and its
    # `--gpus all`) would sit there; the agent removes it by name.
    class Hangs(FakeDocker):
        def __call__(self, args, *, timeout=30.0, input=None):
            if args[0] == "run":
                self.calls.append((list(args), input))
                return CommandResult(("docker", *args), -1, "partial", "timed out", timeout, True)
            return super().__call__(args, timeout=timeout, input=input)

    hung = Hangs()
    code, out, err = ImageJobs(hung).probe("img:1", "while True: pass", gpus=True, timeout_s=3)
    assert (code, out) == (-1, "partial") and "did not finish within 3s" in err
    run = hung.of("run")[0]
    assert hung.of("rm") == [["rm", "-f", run[run.index("--name") + 1]]]


def test_prune_keeps_named_versions_and_reports_what_it_could_not_remove(tmp_path):
    root = tmp_path / "hf"
    for v in ("0.10.0", "0.11.0", "0.9.0"):
        (root / "derate-runtime-cache" / "vllm" / v).mkdir(parents=True)
    assert ImageJobs.prune_runtime_cache("vllm", ["0.11.0", "0.10.0"], hf_cache_root=root) == {
        "removed": ["0.9.0"], "failed": {},
    }
    assert sorted(p.name for p in (root / "derate-runtime-cache" / "vllm").iterdir()) == ["0.10.0", "0.11.0"]
    assert ImageJobs.prune_runtime_cache("sglang", [], hf_cache_root=root) == {"removed": [], "failed": {}}
    assert ImageJobs.prune_runtime_cache("vllm", [], hf_cache_root=None) == {"removed": [], "failed": {}}
    # A tree this process cannot delete (root-owned in production; a
    # read-only parent here) is named, not counted as gone.
    stuck = root / "derate-runtime-cache" / "vllm" / "0.10.0"
    (stuck / "inductor").mkdir()
    (stuck / "inductor" / "kernel.so").write_bytes(b"x")
    (stuck / "inductor").chmod(0o500)
    try:
        out = ImageJobs.prune_runtime_cache("vllm", ["0.11.0"], hf_cache_root=root)
    finally:
        (stuck / "inductor").chmod(0o700)
    assert out["removed"] == [] and list(out["failed"]) == ["0.10.0"]
    assert "kernel.so" in out["failed"]["0.10.0"] or "inductor" in out["failed"]["0.10.0"]
    assert stuck.exists()
