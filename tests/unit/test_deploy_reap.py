"""The reap predicate: what may be cleared, and everything that may not.

Written against the development box's real population, because that box is
where the naive rule would have done damage. Four containers were launched by
a coordinator running INSIDE a container and independently adopted by a
second coordinator on the host, so each one is simultaneously "mine" to one
store and "unclaimed" to the other. Every command line below is copied from
it verbatim; the containers are now the launcher's, labelled and listed by
the node agents' workload tables.

The test that matters is
`test_a_container_whose_backend_answers_is_never_reapable_even_with_no_record`:
it removes the record entirely, which is the condition a peer coordinator's
container presents, and asserts the identity probe alone still refuses. That is
the veto the whole design rests on.
"""

from __future__ import annotations

import pytest

from backend.models.Drate_infrince.agentclient import AgentError
from backend.models.deploy import reap
from backend.models.deploy.reap import ContainerFacts, classify
from tests import fixtures as fx
from tests.unit.fakes import FakeAgentClient, FakeRegistry

# The four real launches, and the ports they answer on.
QWEN_05B = (
    "/usr/bin/python3 /usr/local/bin/vllm serve Qwen/Qwen2.5-0.5B-Instruct "
    "--served-model-name Qwen2.5-0.5B-Instruct --host 0.0.0.0 --port 8101 "
    "--tensor-parallel-size 1 --pipeline-parallel-size 1 --max-model-len 32768 "
    "--max-num-seqs 1 --gpu-memory-utilization 0.05 --trust-remote-code"
)
QWEN_4B_AWQ = (
    "/usr/bin/python3 /usr/local/bin/vllm serve Qwen/Qwen3-4B-AWQ "
    "--served-model-name Qwen3-4B-AWQ --host 0.0.0.0 --port 8102 "
    "--tensor-parallel-size 1 --pipeline-parallel-size 1 --max-model-len 40960 "
    "--max-num-seqs 1 --gpu-memory-utilization 0.08 --trust-remote-code"
)

OLD = 100_000.0  # far past any readiness window
WID = "dw-648b629fb11e"
WID_2 = "dw-2102cb4f1d6f"


def facts(workload_id, *, command=QWEN_05B, age_s=OLD, running=True, ephemeral=False):
    return ContainerFacts(
        name="derate-%s-r0" % workload_id, image="sha256:img",
        age_s=age_s, running=running, workload_id=workload_id,
        node_id="spark-01", host="127.0.0.1", ephemeral=ephemeral, command=command,
        hosts=("127.0.0.1",),
    )


def verdict(f, *, live=(), terminal=(), min_age_s=1800.0, probe_fn=None):
    return classify(
        f,
        workload_ids_live=set(live),
        workload_ids_terminal=set(terminal),
        min_age_s=min_age_s,
        probe_fn=probe_fn or (lambda url, **kw: (False, "connection refused")),
    )


def _answers(url, **kw):
    return True, None


# -- what is never touched --------------------------------------------------


def test_a_label_that_is_not_the_launchers_is_never_reapable():
    """The agent lists only labelled containers; a label somebody else wrote
    (or a pre-cutover name that reached the table somehow) is not derate's
    to judge. `read_containers` already drops these; `classify` refuses them
    again so no caller can hand one in."""
    result = verdict(facts(None))
    assert result.reapable is False
    assert "not a derate workload label" in result.reason


def test_an_ephemeral_workload_is_never_reapable():
    """A links calibration or the harness: not a deployment, and it removes
    its own containers when it is done."""
    result = verdict(facts(WID, ephemeral=True))
    assert result.reapable is False
    assert "ephemeral" in result.reason


def test_a_container_whose_backend_answers_is_never_reapable_even_with_no_record():
    """THE guard. No record at all -- the condition a peer coordinator's
    container presents -- and the identity probe alone keeps it. Four
    live models on the box this was written on."""
    result = verdict(facts(WID_2, command=QWEN_4B_AWQ), probe_fn=_answers)
    assert result.reapable is False
    assert result.reason == "serving Qwen/Qwen3-4B-AWQ on :8102"
    assert result.port == 8102


def test_a_live_record_keeps_a_container_whose_port_has_gone_silent():
    """A wedged backend under a live record is Stop's problem and the health
    watch's, never a reaper's."""
    result = verdict(facts(WID), live=[WID])
    assert result.reapable is False
    assert "live deployment record claims it" in result.reason


def test_a_container_inside_the_readiness_window_is_never_reapable():
    """CUDA graph capture alone is 40s+, and a large model is far longer. A
    launch is legitimately up with a silent port for the whole window."""
    result = verdict(facts(WID, age_s=120.0))
    assert result.reapable is False
    assert "readiness window" in result.reason


def test_a_missing_start_time_reads_as_brand_new():
    """The age clause is a veto, so failing to read an age has to fall on the
    side of touching nothing -- `read_containers` turns a row with no
    `started_at` into age 0, which this keeps."""
    result = verdict(facts(WID, age_s=0.0))
    assert result.reapable is False
    assert "readiness window" in result.reason


def test_an_unrecognised_serve_command_is_left_alone():
    """The same stance autoadopt.py takes when it cannot parse a command: a
    future engine this build cannot read must not be garbage by default."""
    result = verdict(facts(WID, command="/bin/sleep infinity"))
    assert result.reapable is False
    assert "not one this build recognises" in result.reason


def test_a_port_serving_a_different_model_is_reported_and_not_reaped():
    """`wrong_model` means the evidence is about somebody ELSE's process, so
    it justifies nothing about this container."""
    from backend.models.deploy import health

    result = verdict(
        facts(WID),
        probe_fn=lambda url, **kw: (
            False,
            "%s: serves 'other-model'" % health._MISMATCH_MARK,
        ),
    )
    assert result.reapable is False
    assert "answers as something else" in result.reason


def test_an_exited_container_under_a_live_record_is_left_to_the_post_mortem():
    """The launcher reads the exit code and the tail off it and then removes
    it; the record in a live state says that is about to happen."""
    result = verdict(facts(WID, running=False), live=[WID])
    assert result.reapable is False
    assert "already exited" in result.reason


def test_an_exited_container_nobody_live_claims_is_reapable():
    """No live record means no post-mortem is coming: with a finished record,
    or none, the container would otherwise sit on the node for ever."""
    for terminal in ([], [WID]):
        result = verdict(facts(WID, running=False), terminal=terminal)
        assert result.reapable is True
        assert "no live deployment record" in result.reason
    # ...once it is old enough that no post-mortem can still be reading it:
    # FAILED is written before the exit code is read, on a thread.
    young = verdict(facts(WID, running=False, age_s=2.0), terminal=[WID])
    assert young.reapable is False
    assert "post-mortem may still be reading it" in young.reason


def test_a_finished_record_never_overrides_a_backend_that_still_answers():
    """The bug this module found in itself, in dry run, on the live box.
    A peer restarted the coordinator, its records went STOPPED, and two
    containers still serving came back REAP because the terminal clause
    sat above the probe. The probe is unconditional."""
    result = verdict(
        facts(WID_2, command=QWEN_4B_AWQ),
        terminal=[WID_2],
        probe_fn=_answers,
    )
    assert result.reapable is False
    assert result.reason == "serving Qwen/Qwen3-4B-AWQ on :8102"


# -- what is ----------------------------------------------------------------


def test_a_container_under_a_finished_record_is_exactly_the_orphan_to_reap():
    """derate launched it, derate recorded it as over, it is still up. The
    sentence says which of the two reapable cases this is."""
    result = verdict(facts(WID), terminal=[WID])
    assert result.reapable is True
    assert "marked finished" in result.reason
    assert "nothing answers on :8101" in result.reason


def test_no_record_and_a_silent_port_is_reapable():
    result = verdict(facts(WID))
    assert result.reapable is True
    assert "nothing answers on :8101" in result.reason
    assert result.workload_id == WID and result.hosts == ("127.0.0.1",)


def test_a_terminal_record_still_waits_out_the_readiness_window():
    """Ordering matters: the age veto is checked before the terminal-record
    clause, so a relaunch under a reused id is not swept mid-load."""
    result = verdict(facts(WID, age_s=10.0), terminal=[WID])
    assert result.reapable is False


# -- refusing to act on a keep ----------------------------------------------


def test_stopping_a_kept_container_is_refused_rather_than_attempted():
    """The act re-derives nothing from the caller: handing it a `keep` verdict
    is a bug in the caller, and it must not become a stopped deployment."""
    kept = verdict(facts(WID_2), probe_fn=_answers)

    class Boom:
        def stop(self, *a, **kw):  # pragma: no cover - must never run
            raise AssertionError("stop() reached for a kept container")

    with pytest.raises(ValueError):
        reap.stop_container(kept, Boom())


def test_a_reapable_workload_is_stopped_through_the_launcher_on_its_hosts():
    """`Launcher.stop(workload_id, hosts=...)`: every rank on every node the
    workload spans, through the node agents -- never a bare `docker rm`."""
    calls = []

    class Launcher:
        def stop(self, workload_id, *, hosts=None, grace_s=10):
            calls.append((workload_id, hosts))
            return True, "spark-01: stopped r0 (exit 137)"

    reapable = verdict(facts(WID))
    assert reap.stop_container(reapable, Launcher()) == (True, "spark-01: stopped r0 (exit 137)")
    assert calls == [(WID, ["127.0.0.1"])]


# -- reading the estate -----------------------------------------------------


def _row(workload_id, *, rank=0, state="running", started_at=1000.0, ephemeral=False):
    return {
        "workload_id": workload_id,
        "rank": rank,
        "container": "derate-%s-r%d" % (workload_id, rank),
        "state": state,
        "exit_code": None,
        "started_at": started_at,
        "image_id": "sha256:img",
        "ephemeral": ephemeral,
    }


def _table(*rows):
    return 200, {"workloads": list(rows), "available": True, "reason": None}


def test_the_estate_is_read_from_every_nodes_workload_table():
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01, fx.SPARK_02))
    agent.script["GET spark-01 /agent/workloads"] = _table(
        _row(WID), _row("dw-aaaaaaaaaaaa", ephemeral=True), _row("dw-bbbbbbbbbbbb", state="exited"),
    )
    agent.script[f"GET spark-01 /agent/workloads/{WID}/command"] = (200, {"argv": QWEN_05B.split()})
    # A two-node workload: head on spark-01, rank 1 on spark-02.
    agent.script["GET spark-02 /agent/workloads"] = _table(_row(WID, rank=1))

    found = reap.read_containers(agent, ["spark-01", "spark-02"], now=1300.0)
    by_id = {f.workload_id: f for f in found}
    assert set(by_id) == {WID, "dw-aaaaaaaaaaaa", "dw-bbbbbbbbbbbb"}
    head = by_id[WID]
    assert head.name == "derate-%s-r0" % WID
    assert head.node_id == "spark-01" and head.host == fx.SPARK_01.address
    assert head.hosts == (fx.SPARK_01.address, fx.SPARK_02.address)
    assert head.age_s == pytest.approx(300.0)
    assert head.running is True and head.command == QWEN_05B
    # Only a running, non-ephemeral head has its command read.
    assert [c[2] for c in agent.of("GET", "/command")] == [f"/agent/workloads/{WID}/command"]
    assert by_id["dw-aaaaaaaaaaaa"].ephemeral is True and by_id["dw-aaaaaaaaaaaa"].command is None
    assert by_id["dw-bbbbbbbbbbbb"].running is False


def test_a_node_that_did_not_answer_contributes_nothing_and_an_estate_nobody_answered_is_none():
    """None is absence of evidence, never an empty estate. One silent node
    out of two drops that node's workloads from the survey; two silent nodes
    is a survey that cannot say anything."""
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01, fx.SPARK_02))
    agent.script["GET spark-01 /agent/workloads"] = AgentError("spark-01", "unreachable")
    agent.script["GET spark-02 /agent/workloads"] = _table(_row(WID_2))
    agent.script[f"GET spark-02 /agent/workloads/{WID_2}/command"] = (200, {"argv": QWEN_4B_AWQ.split()})
    found = reap.read_containers(agent, ["spark-01", "spark-02"])
    assert [f.workload_id for f in found] == [WID_2]

    agent.script["GET spark-02 /agent/workloads"] = AgentError("spark-02", "unreachable")
    assert reap.read_containers(agent, ["spark-01", "spark-02"]) is None
    assert reap.read_containers(agent, ["spark-99"]) is None  # not in the roster at all


def test_a_row_with_no_start_time_is_brand_new():
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01))
    agent.script["GET spark-01 /agent/workloads"] = _table(_row(WID, started_at=None))
    agent.script[f"GET spark-01 /agent/workloads/{WID}/command"] = (200, {"argv": QWEN_05B.split()})
    (found,) = reap.read_containers(agent, ["spark-01"], now=1e9)
    assert found.age_s == 0.0


def test_an_unlabelled_or_foreign_row_is_dropped_before_any_verdict():
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01))
    agent.script["GET spark-01 /agent/workloads"] = _table(
        {"workload_id": "sparkrun_648b629fb11e", "rank": 0, "state": "running"},
        {"rank": 0, "state": "running"},
    )
    assert reap.read_containers(agent, ["spark-01"]) == []


def test_the_survey_reads_records_by_workload_id(tmp_path):
    """A store row claims a workload by the id in its handle; a schema-3
    record (a pre-cutover `cluster_id`) claims nothing here, since none of its
    containers are in any agent's table."""
    from backend.contracts import Deployment, DeploymentState as S
    from backend.models.deploy.store import DeploymentStore

    def deployment(deployment_id, state):
        return Deployment(
            deployment_id, "m", fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm",
            state, None, 4096, 8, None, None,
        )

    store = DeploymentStore(tmp_path)
    store.save(deployment("d-live", S.READY), {"workload_id": WID, "hosts": ["127.0.0.1"], "port": 8101})
    store.save(deployment("d-done", S.STOPPED), {"workload_id": WID_2, "hosts": ["127.0.0.1"], "port": 8102})
    store.save(deployment("d-old", S.FAILED), {"cluster_id": "sparkrun_abc"})

    assert reap._records(tmp_path) == ({WID}, {WID_2})

    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01))
    agent.script["GET spark-01 /agent/workloads"] = _table(_row(WID), _row(WID_2))
    agent.script[f"GET spark-01 /agent/workloads/{WID}/command"] = (200, {"argv": QWEN_05B.split()})
    agent.script[f"GET spark-01 /agent/workloads/{WID_2}/command"] = (200, {"argv": QWEN_4B_AWQ.split()})
    verdicts = reap.survey(
        state_dir=tmp_path, client=agent, node_ids=["spark-01"], min_age_s=0.0, now=1e9,
        probe_fn=lambda url, **kw: (False, "connection refused"),
    )
    by_id = {v.workload_id: v for v in verdicts}
    assert by_id[WID].reapable is False and "live deployment record" in by_id[WID].reason
    assert by_id[WID_2].reapable is True and "marked finished" in by_id[WID_2].reason


def test_a_store_that_cannot_be_read_surveys_nothing(tmp_path, monkeypatch):
    """None, not empty sets: with no live set every exited container would
    read as unclaimed and reapable, so a store this process cannot read is a
    survey it refuses to make."""
    from backend.models.deploy import store as store_mod

    class Broken:
        def __init__(self, *a, **k):
            pass

        def load_all(self):
            raise OSError("permission denied")

    monkeypatch.setattr(store_mod, "DeploymentStore", Broken)
    assert reap._records(tmp_path) is None
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01))
    agent.script["GET spark-01 /agent/workloads"] = _table(_row(WID, state="exited"))
    assert reap.survey(state_dir=tmp_path, client=agent, node_ids=["spark-01"], min_age_s=0.0, now=1e9) == []
