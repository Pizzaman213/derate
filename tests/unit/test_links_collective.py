"""The nccl-torch rung and the calibration built on it.

`collective.run_collective` starts one ephemeral workload per node through the
node agents -- the same verb a launch uses -- so what these tests pin is the
wire: what each agent is asked to start, that both ranks are torn down on
every path, and that a fabric which will not converge comes back as a sentence
rather than an exception. The fabric itself is the `FakeAgentClient`.
"""

from __future__ import annotations

import base64
from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.cluster.links import Endpoint, LinkService, collective, measure
from backend.cluster.links.runner import CommandResult
from backend.models.Drate_infrince.agentclient import AgentError, NodeRef
from backend.models.Drate_infrince.command import IFACE_SENTINEL, WorkloadStart
from tests import fixtures as fx
from tests.unit.fakes import FakeAgentClient, FakeRegistry
from tests.unit.test_links import T0, FakeRunner, ScriptedMeasurer, link

HERE = replace(fx.SPARK_01, node_id="here", hostname="here")
THERE = replace(fx.SPARK_02, node_id="there", hostname="there")
WID = "dw-0123456789ab"
MARKER_LINE = (
    '__derate_collective {"rank": 0, "world": 2, "nccl": "2.31.2", "rows": ['
    '{"bytes": 8, "us": 13.36, "busbw_gbps": 0.0}, '
    '{"bytes": 64, "us": 14.0, "busbw_gbps": 18.49}]}\n'
)


def agent() -> FakeAgentClient:
    return FakeAgentClient(FakeRegistry(HERE, THERE))


def refs() -> tuple[NodeRef, NodeRef]:
    """Rank 0 here, rank 1 there, both at their DATA-PLANE address."""
    return (
        NodeRef("here", "10.0.0.1", "http://192.168.11.13:18081", "tok-here"),
        NodeRef("there", "10.0.0.2", "http://192.168.11.14:18081", "tok-there"),
    )


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


@pytest.fixture
def fixed_id(monkeypatch):
    monkeypatch.setattr(collective, "secrets", SimpleNamespace(token_hex=lambda n: "0123456789ab"))


def _exited(node: str, client: FakeAgentClient, rank: int) -> None:
    client.script[f"GET {node} /agent/workloads/{WID}"] = (
        200, {"ranks": [{"rank": rank, "state": "exited", "exit_code": 0}]},
    )


def run(client, *, env=None, clock=None, **kw):
    local, peer = refs()
    clock = clock or FakeClock()
    return collective.run_collective(
        image="img", sizes=[8, 64], local=local, peer=peer, env=env, client=client,
        clock=clock, sleep=clock.sleep, **kw,
    )


# ==========================================================================
# run_collective: the wire
# ==========================================================================


def test_both_ranks_are_posted_as_ephemeral_gpu_workloads_and_rank_0s_log_is_read(fixed_id):
    client = agent()
    _exited("here", client, 0)
    _exited("there", client, 1)
    client.script[f"GET here /agent/workloads/{WID}/logs"] = (200, "noise\n" + MARKER_LINE)

    result = run(client, env={"NCCL_MAX_NCHANNELS": "2"}, port=29555)

    assert result.ok and result.nccl == "2.31.2" and result.at(64)["busbw_gbps"] == 18.49
    assert result.env == {"NCCL_MAX_NCHANNELS": "2"}

    posts = client.of("POST", r"^/agent/workloads$")
    assert [(node, body["rank"]) for _, node, _, body in posts] == [("here", 0), ("there", 1)]
    for _, _, _, body in posts:
        start = WorkloadStart.from_dict(body)  # the agent will accept it
        assert start.ephemeral is True and start.needs_gpu is True
        assert start.mount_hf_cache is False and start.gpu_ids is None
        assert start.engine == "" and start.deployment_id == collective.DEPLOYMENT_ID
        assert start.image == "img" and start.shm_size == "2g" and start.port is None
        env = dict(start.env)
        assert env["MASTER_ADDR"] == "10.0.0.1", "the local node's DATA-PLANE address"
        assert env["MASTER_PORT"] == "29555" and env["WORLD_SIZE"] == "2"
        assert env["NCCL_SOCKET_IFNAME"] == IFACE_SENTINEL, "the agent names its own interface"
        assert env["NCCL_MAX_NCHANNELS"] == "2"
        assert start.argv[:2] == ("python3", "-c") and start.argv[3:] == ("8,64", "10", "50")
    assert dict(posts[0][3]["env"])["RANK"] == "0" and dict(posts[1][3]["env"])["RANK"] == "1"

    # The log is read once, on rank 0, and both ranks are removed afterwards.
    assert [c[1] for c in client.of("GET", r"/logs$")] == ["here"]
    assert client.of("GET", r"/logs$")[0][3] == {"rank": 0, "tail": 2000}
    deletes = client.of("DELETE", rf"^/agent/workloads/{WID}$")
    assert sorted(c[1] for c in deletes) == ["here", "there"]
    assert all(c[3] == {"grace": 5} for c in deletes)


def test_the_stub_decodes_to_the_worker_and_leaves_argv_alone():
    """A `WorkloadStart` token may not carry a newline, so the worker travels
    base64-encoded inside a one-line stub."""
    stub = collective._WORKER_STUB
    assert "\n" not in stub
    encoded = stub[len("import base64;exec(base64.b64decode('"):-len("'))")]
    assert base64.b64decode(encoded).decode() == collective._WORKER
    assert "sys.argv[1]" in collective._WORKER, "sizes still arrive as argv[1] under -c"


def test_a_refusal_on_rank_1_deletes_rank_0_and_reports_the_agents_message(fixed_id):
    client = agent()
    client.script["POST there /agent/workloads"] = (
        409, {"code": "docker_failed", "message": "docker create: no such image img"},
    )

    result = run(client)

    assert not result.ok
    assert result.error == "there: refused rank 1: docker create: no such image img"
    assert not client.of("GET", r"/agent/workloads/"), "nothing was polled"
    assert sorted(c[1] for c in client.of("DELETE", r"")) == ["here", "there"]


def test_an_unreachable_peer_is_the_error_in_the_clients_words(fixed_id):
    client = agent()
    client.script["POST there /agent/workloads"] = AgentError("there", "unreachable (ConnectError: refused)")

    result = run(client)

    assert result.error == "there: unreachable (ConnectError: refused)"
    assert sorted(c[1] for c in client.of("DELETE", r"")) == ["here", "there"]


def test_a_timeout_reports_the_classified_output_and_still_deletes(fixed_id):
    """The fake never leaves `running`. Rank 0 printed nothing; rank 1's log
    carries NCCL's own words, which is why both tails are joined before
    `_classify` reads them."""
    client = agent()
    client.script[f"GET here /agent/workloads/{WID}/logs"] = (200, "")
    client.script[f"GET there /agent/workloads/{WID}/logs"] = (
        200, "spark-02:1:1 [0] NCCL INFO NET/IB : No device found.\n",
    )
    clock = FakeClock()

    result = run(client, clock=clock, timeout_s=5.0)

    assert result.error == "the container cannot see /dev/infiniband"
    assert clock.t >= 5.0 and clock.slept == [1.0] * 5, "polled once a second to the deadline"
    assert len(client.of("GET", rf"^/agent/workloads/{WID}$")) >= 2 * 5
    assert sorted(c[1] for c in client.of("DELETE", r"")) == ["here", "there"]


def test_a_timeout_with_nothing_recognisable_is_the_plain_sentence(fixed_id):
    client = agent()
    client.script[f"GET here /agent/workloads/{WID}/logs"] = (200, "warming up\n")
    client.script[f"GET there /agent/workloads/{WID}/logs"] = (200, "")
    assert run(client, timeout_s=2.0).error == "the collective did not complete"


def test_a_rank_the_agent_has_already_dropped_counts_as_finished(fixed_id):
    """A removed rank's row is gone, and the agent answers 404 with its own
    code. That is "finished", not "unknown"."""
    client = agent()
    _exited("here", client, 0)
    client.script[f"GET there /agent/workloads/{WID}"] = (404, {"code": "unknown_workload"})
    client.script[f"GET here /agent/workloads/{WID}/logs"] = (200, MARKER_LINE)
    clock = FakeClock()
    assert run(client, clock=clock).ok
    assert clock.slept == [], "no wait was needed"


def test_a_loopback_rendezvous_is_refused_before_anything_is_posted():
    client = agent()
    local, peer = refs()
    result = collective.run_collective(
        image="img", sizes=[8], local=replace(local, host="127.0.0.1"), peer=peer, client=client,
    )
    assert result.error == "master_addr must be an address the peer can reach, not loopback"
    assert client.calls == []


def test_a_log_that_cannot_be_read_is_not_an_exception(fixed_id):
    client = agent()
    _exited("here", client, 0)
    _exited("there", client, 1)
    client.script[f"GET here /agent/workloads/{WID}/logs"] = AgentError("here", "unreachable (ReadTimeout)")
    client.script[f"GET there /agent/workloads/{WID}/logs"] = (200, "")
    result = run(client)
    assert result.error == "the collective did not complete"
    assert sorted(c[1] for c in client.of("DELETE", r"")) == ["here", "there"]


# ==========================================================================
# TorchNcclMeasurer: the rung
# ==========================================================================


def test_the_ladder_prefers_a_real_collective_over_a_scaled_estimate():
    """Order is the whole point of the rung.

    `NcclMeasurer` stays first so a box with nccl-tests keeps the reference.
    `nccl-torch` sits above `ib_write_bw` because an estimate must never beat
    a measurement -- and until this rung existed the estimate always won by
    default, since nccl-tests is installed nowhere in this estate.
    """
    methods = [m.method for m in measure.default_measurer()._measurers]
    assert methods.index("nccl-torch") < methods.index("ib_write_bw")
    assert methods.index("nccl-tests") < methods.index("nccl-torch")
    assert methods.index("ib_write_bw") < methods.index("tcp")


def test_the_collective_rung_reports_a_collective_latency_not_a_write(monkeypatch):
    """The 8-byte time IS `latency_us`, and it is the first honest one this
    ladder has produced: the rung below reports None rather than passing off an
    `ib_write_lat` -- a one-sided 2-byte RDMA write -- as the cost of a
    two-rank all-reduce. And the refs it hands the collective carry the
    ENDPOINT's address, not the registry's: the data-plane one is the one
    rank 1 has to dial back on."""
    seen = {}

    def fake_run(**kw):
        seen.update(kw)
        return collective.CollectiveResult(
            rows=[
                {"bytes": 8, "us": 13.36, "busbw_gbps": 0.0},
                {"bytes": 64 << 20, "us": 7000.0, "busbw_gbps": 18.49},
            ],
            nccl="2.31.2",
        )

    monkeypatch.setattr(collective, "run_collective", fake_run)
    client = agent()
    m = measure.TorchNcclMeasurer(FakeRunner(), clock=lambda: T0, image="img", agent=client)
    link = m.measure(Endpoint("here", "10.0.0.1", is_local=True), Endpoint("there", "10.0.0.2"))

    assert link is not None
    assert link.method == "nccl-torch"
    assert link.latency_us == pytest.approx(13.36, abs=0.01)
    # busbw at the LARGEST size is the bandwidth, and it is measured rather
    # than raw RDMA scaled by a constant -- so IB_TO_NCCL_RATIO does not apply.
    assert link.all_reduce_gbps == pytest.approx(18.49, abs=0.01)
    assert link.annotation.estimated is False
    assert link.annotation.scale_factor is None
    notes = " ".join(link.annotation.notes)
    assert "same build the engine runs" in notes
    assert "8-byte COLLECTIVE" in notes

    assert seen["client"] is client and seen["image"] == "img"
    assert (seen["local"].node_id, seen["local"].host) == ("here", "10.0.0.1")
    assert (seen["peer"].node_id, seen["peer"].host) == ("there", "10.0.0.2")
    assert seen["local"].token == "tok-here" and seen["peer"].agent_url.endswith(":18081")


def test_a_fabric_that_will_not_complete_falls_through_rather_than_inventing(monkeypatch):
    """None, so the ladder descends. The alternative -- a zero, or the
    estimate's number wearing this rung's method name -- is the invented
    figure this whole package exists to refuse."""
    monkeypatch.setattr(
        collective, "run_collective",
        lambda **kw: collective.CollectiveResult(error="IB queue-pair fault"),
    )
    m = measure.TorchNcclMeasurer(FakeRunner(), clock=lambda: T0, image="img", agent=agent())
    assert m.measure(Endpoint("here", "h1", is_local=True), Endpoint("there", "h2")) is None


def test_the_rung_refuses_a_pair_this_host_is_not_part_of():
    """Rank 0 has to run somewhere. A coordinator that is neither endpoint
    would be timing someone else's fabric."""
    m = measure.TorchNcclMeasurer(FakeRunner(), clock=lambda: T0, image="img", agent=agent())
    assert m.measure(Endpoint("here", "h1"), Endpoint("there", "h2")) is None


def test_a_node_the_registry_cannot_address_is_none_not_an_exception(monkeypatch):
    called = []
    monkeypatch.setattr(collective, "run_collective", lambda **kw: called.append(kw))
    m = measure.TorchNcclMeasurer(FakeRunner(), clock=lambda: T0, image="img", agent=agent())
    assert m.measure(Endpoint("here", "h1", is_local=True), Endpoint("stranger", "h3")) is None
    assert called == []


class _HasImage(FakeRunner):
    def which(self, name):
        return "/usr/bin/docker" if name == "docker" else None

    def run(self, argv, timeout=60.0, env=None):
        assert argv[0] == "docker", argv
        return CommandResult(tuple(argv), 0, "[{}]", "", 0.01)


def test_available_is_true_when_the_image_is_here_and_there_is_an_agent():
    """A rung that measures correctly and reports itself unavailable never
    runs, which is indistinguishable from not having written it.

    This one did exactly that on first try: `available()` called
    `runner.run(None, argv)` when the protocol is `run(argv)`, so it raised,
    returned False, and the ladder would have descended to the estimate for
    ever while the rung worked perfectly when called directly.
    """
    assert measure.TorchNcclMeasurer(_HasImage(), image="img", agent=agent()).available() is True


def test_available_is_false_without_an_agent_docker_or_the_image():
    """All three are real states on a node that can still measure other
    rungs. No agent is a `LinkService` built without a registry: there is
    nobody to start the ranks through."""

    class NoDocker(FakeRunner):
        def which(self, name):
            return None

    class NoImage(FakeRunner):
        def which(self, name):
            return "/usr/bin/docker"

        def run(self, argv, timeout=60.0, env=None):
            return CommandResult(tuple(argv), 1, "", "No such image", 0.01)

    assert measure.TorchNcclMeasurer(_HasImage(), image="img").available() is False
    assert measure.TorchNcclMeasurer(NoDocker(), image="img", agent=agent()).available() is False
    assert measure.TorchNcclMeasurer(NoImage(), image="img", agent=agent()).available() is False


# ==========================================================================
# LinkService.calibrate: the sweep built on the rung
# ==========================================================================


class FakeCollective:
    """A two-rank collective that answers from a script instead of a fabric.

    Injected for the reason `measurer` and `clock` are injected everywhere
    else here: the real one starts a container on each node, so a unit test
    using it would be a test about what else is on the machine.
    """

    def __init__(self, by_env=None, fail=()):
        #: env-tuple -> {size: (microseconds, busbw_gbps)}
        self.by_env = by_env or {}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, *, image, sizes, local, peer, env=None, client=None, **kw):
        env = env or {}
        key = tuple(sorted(env.items()))
        self.calls.append({"env": dict(env), "local": local, "peer": peer,
                           "client": client, "image": image})
        if key in self.fail:
            return collective.CollectiveResult(error="the collective did not complete", env=dict(env))
        table = self.by_env.get(key, {})
        rows = [
            {"bytes": n, "us": table.get(n, (10.0, 1.0))[0],
             "busbw_gbps": table.get(n, (10.0, 1.0))[1]}
            for n in sizes
        ]
        return collective.CollectiveResult(rows=rows, nccl="2.31.2", env=dict(env))


def _calibrating_service(tmp_path, monkeypatch, fake, *, records=None, agent_client=None):
    from backend.models.bench import measurements as M

    monkeypatch.setattr(M, "nccl_records_dir", lambda: records or (tmp_path / "nccl"))
    return LinkService(
        path=tmp_path / "links.json",
        measurer=ScriptedMeasurer("nccl-tests", link()),
        local_node_id="here",
        data_plane_addresses={"here": "10.0.0.1", "there": "10.0.0.2"},
        collective_fn=fake,
        auto_calibrate=True,
        agent=agent_client if agent_client is not None else agent(),
    )


def test_calibration_times_every_candidate_and_stores_a_row_per_size(tmp_path, monkeypatch):
    """The body of `calibrate`, which until now no test reached at all -- the
    only one that called it returned at the not-an-endpoint guard."""
    from backend.models.bench import measurements as M

    D, B = M.DECODE_COLLECTIVE_BYTES, M.BULK_COLLECTIVE_BYTES
    fake = FakeCollective({
        (): {D: (17.7, 0.3), B: (1.0, 8.1)},
        (("NCCL_MAX_NCHANNELS", "1"),): {D: (18.3, 0.3), B: (1.0, 10.9)},
        (("NCCL_MAX_NCHANNELS", "2"),): {D: (17.4, 0.3), B: (1.0, 17.7)},
        (("NCCL_MAX_NCHANNELS", "4"),): {D: (21.9, 0.3), B: (1.0, 18.6)},
    })
    service = _calibrating_service(tmp_path, monkeypatch, fake)

    written = service.calibrate("here", "there", image="img")
    assert written == len(LinkService.CALIBRATION_ENVS) * 2, written
    assert [c["env"] for c in fake.calls] == list(LinkService.CALIBRATION_ENVS)

    # Rank 0 runs on the LOCAL node, and the records are keyed by NODE ID --
    # an address-keyed record is one the planner can never match.
    assert all(c["local"].host == "10.0.0.1" and c["peer"].host == "10.0.0.2" for c in fake.calls)
    assert M.matching_nccl("here", "there", image="img")

    # And the winner is the one that is faster in bulk AND no worse at decode.
    assert M.tuning_env("here", "there", image="img") == {"NCCL_MAX_NCHANNELS": "2"}


def test_a_candidate_that_will_not_run_is_recorded_and_the_rest_continue(tmp_path, monkeypatch):
    """"Nobody tried" and "tried and the fabric refused" are different answers,
    and an absent record cannot tell them apart."""
    from backend.models.bench import measurements as M

    D, B = M.DECODE_COLLECTIVE_BYTES, M.BULK_COLLECTIVE_BYTES
    fake = FakeCollective(
        {(): {D: (17.0, 0.3), B: (1.0, 8.0)},
         (("NCCL_MAX_NCHANNELS", "2"),): {D: (16.0, 0.3), B: (1.0, 18.0)}},
        fail={(("NCCL_MAX_NCHANNELS", "1"),)},
    )
    service = _calibrating_service(tmp_path, monkeypatch, fake)
    service.calibrate("here", "there", image="img")

    assert len(fake.calls) == len(LinkService.CALIBRATION_ENVS), "a failure stops nothing"
    failures = [r for r in M.matching_nccl("here", "there", image="img") if r.error]
    assert len(failures) == 1 and failures[0].env == {"NCCL_MAX_NCHANNELS": "1"}
    # ...and a failed candidate is never crowned.
    assert M.tuning_env("here", "there", image="img") == {"NCCL_MAX_NCHANNELS": "2"}


def test_a_default_that_cannot_run_stops_the_calibration(tmp_path, monkeypatch):
    """Every candidate is measured against the default. With no default there
    is nothing to be better than, so spending the fabric on the rest would
    produce rows nothing can read."""
    from backend.models.bench import measurements as M

    fake = FakeCollective({}, fail={()})
    service = _calibrating_service(tmp_path, monkeypatch, fake)
    service.calibrate("here", "there", image="img")

    assert len(fake.calls) == 1, "stopped after the default failed"
    assert M.tuning_env("here", "there", image="img") == {}


def test_calibration_hands_the_collective_the_agent_and_the_data_plane_refs(tmp_path, monkeypatch):
    """The ranks are started through the agents, dialled at the DATA-PLANE
    address `_endpoint` chose -- the management address the registry knows
    may not be on the fabric at all, and rank 1 has to reach rank 0 on the
    address it is given. NCCL's bootstrap interface is no longer looked up
    here: each agent substitutes its own for the sentinel."""
    client = agent()
    fake = FakeCollective()
    service = _calibrating_service(tmp_path, monkeypatch, fake, agent_client=client)
    service.calibrate("here", "there", image="img")
    assert fake.calls and all(c["client"] is client for c in fake.calls)
    first = fake.calls[0]
    assert (first["local"].node_id, first["local"].host, first["local"].token) == ("here", "10.0.0.1", "tok-here")
    assert (first["peer"].node_id, first["peer"].host) == ("there", "10.0.0.2")


def test_calibrate_writes_nothing_without_an_agent_or_for_a_node_the_registry_lacks(tmp_path, monkeypatch):
    """No registry means no agent client, and no agent client means nobody
    to start a rank through: zero rows, not an exception and not a guess."""
    from backend.models.bench import measurements as M

    monkeypatch.setattr(M, "nccl_records_dir", lambda: tmp_path / "nccl")
    fake = FakeCollective()
    orphan = LinkService(
        path=tmp_path / "links.json", local_node_id="here",
        data_plane_addresses={"here": "10.0.0.1", "there": "10.0.0.2"}, collective_fn=fake,
    )
    assert orphan.calibrate("here", "there", image="img") == 0

    stranger = _calibrating_service(tmp_path, monkeypatch, fake, agent_client=FakeAgentClient(FakeRegistry(HERE)))
    assert stranger.calibrate("here", "there", image="img") == 0
    assert fake.calls == []


def test_a_measurement_of_an_unknown_pair_really_calibrates_it(tmp_path, monkeypatch):
    """End to end through the trigger, with the real `calibrate` rather than a
    stub for it -- the earlier trigger test monkeypatched the whole thing, so
    it proved the call happened and nothing about what the call did."""
    from backend.models.bench import measurements as M

    D, B = M.DECODE_COLLECTIVE_BYTES, M.BULK_COLLECTIVE_BYTES
    fake = FakeCollective({
        (): {D: (17.0, 0.3), B: (1.0, 8.0)},
        (("NCCL_MAX_NCHANNELS", "2"),): {D: (16.0, 0.3), B: (1.0, 18.0)},
    })
    service = _calibrating_service(tmp_path, monkeypatch, fake)

    assert M.tuning_env("here", "there", image="img") == {}
    service.measure("here", "there")
    assert fake.calls, "the measurement calibrated the pair"

    before = len(fake.calls)
    service.measure("here", "there")
    assert len(fake.calls) == before, "and does not do it again"
