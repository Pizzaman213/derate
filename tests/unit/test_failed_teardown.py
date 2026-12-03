"""A FAILED deployment's containers are removed, and its name is readable.

Three leaks, one consequence -- GPU memory held by a workload nothing tracks:

- a backend that stopped answering went to FAILED and its containers stayed
  up (a dead engine does not kill its container);
- `stop()` returned early for every finished record, so DELETE on a FAILED
  one never ran `sparkrun stop`;
- the adopt/reap container-name expression read only `sparkrun_<hex>_solo`,
  so a multi-node launch's `_node_<rank>` containers and a 0.3.x two-segment
  id were invisible to the stray survey.
"""

from __future__ import annotations

from backend.contracts import DeploymentState as S
from backend.models.deploy.adopt import cluster_id_from_container_name
from backend.models.deploy.sparkrun import CLUSTER_ID_RE
from tests import fixtures as fx
from tests.unit.test_deploy import FakeProbe, make_manager, wait_for


def _ready(manager, shape=fx.QWEN3_30B_A3B):
    dep = manager.launch(shape, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64)
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    return dep, manager.handles()[dep.deployment_id]["cluster_id"]


def test_a_backend_that_stops_answering_is_torn_down_after_its_post_mortem(tmp_path):
    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe, poll_interval_s=0.01)
    try:
        dep, cluster_id = _ready(manager)
        read_before_stop: list[bool] = []
        tails = manager.adapter.rank_log_tails

        def tails_then_note(*a, **kw):
            read_before_stop.append(cluster_id not in manager.adapter.stops)
            return tails(*a, **kw)

        manager.adapter.rank_log_tails = tails_then_note
        probe.kill(dep.backend_url)
        manager.tick()
        manager.tick()

        assert manager.get(dep.deployment_id).state is S.FAILED
        assert wait_for(lambda: cluster_id in manager.adapter.stops, timeout=5.0)
        assert not manager.adapter.is_running(cluster_id)
        # The logs are read out of the containers BEFORE they are removed.
        assert read_before_stop == [True]
    finally:
        manager.close()


def test_a_late_teardown_spares_a_relaunch_that_drew_the_same_cluster_id(tmp_path):
    """sparkrun hashes runtime, model, hosts, port and name into the id, so a
    relaunch onto the same port gets the dead one's id."""
    manager = make_manager(tmp_path)
    try:
        first, cluster_id = _ready(manager)
        second, _ = _ready(manager, fx.GPT_OSS_120B)
        with manager._lock:
            manager._records[first.deployment_id].handle["cluster_id"] = "sparkrun_aaaaaaaaaaaa"
            manager._records[second.deployment_id].handle["cluster_id"] = "sparkrun_aaaaaaaaaaaa"
            manager._records[first.deployment_id].deployment.state = S.FAILED
        manager.adapter.stops.clear()
        manager._teardown_failed(manager._records[first.deployment_id])
        assert manager.adapter.stops == []
    finally:
        manager.close()


def test_deleting_a_failed_deployment_still_runs_sparkrun_stop(tmp_path):
    manager = make_manager(tmp_path)
    try:
        dep, cluster_id = _ready(manager)
        with manager._lock:
            manager._records[dep.deployment_id].deployment.state = S.FAILED
        manager.adapter.stops.clear()

        assert not manager.dismissed(dep.deployment_id)
        manager.stop(dep.deployment_id)

        assert manager.adapter.stops == [cluster_id]
        assert not manager.adapter.is_running(cluster_id)
        assert manager.get(dep.deployment_id).state is S.FAILED
        # ...and the crash restart may not bring it back (restart.py asks).
        assert manager.dismissed(dep.deployment_id)
    finally:
        manager.close()


def test_a_stop_of_a_workload_already_gone_is_success(tmp_path):
    """Deleting a FAILED record whose containers are already gone must not be
    reported as containers left behind."""
    import subprocess

    from backend.models.deploy.sparkrun import SparkrunAdapter

    adapter = SparkrunAdapter(recipe_dir=tmp_path, binary="sh", env={})
    answers = {
        "gone": (1, "Error response from daemon: No such container: sparkrun_aaaaaaaaaaaa_solo"),
        "broken": (1, "ssh: connect to host 10.0.0.2 port 22: No route to host"),
    }
    for case, (rc, out) in answers.items():
        adapter._run = lambda argv, timeout, env=None, rc=rc, out=out: (
            subprocess.CompletedProcess(argv, rc, out, "")
        )
        ok, _ = adapter.stop("sparkrun_aaaaaaaaaaaa", hosts=["10.0.0.2"])
        assert ok is (case == "gone"), case


# What sparkrun 0.2.40 printed for d-22aba66e on 2026-12-02: both ranks up,
# then exit 1 because the head's master-port probe could not run. Its two
# containers were still running minutes after the record went FAILED.
_HEAD_TIMEOUT = """[5/6] Launching vllm runtime
Head node failed to become ready on 192.168.0.172.
  done (128.6s)
Cluster:   sparkrun_e095df78dc3f
Serve command:
  vllm serve \\
"""


def test_a_run_that_exits_1_after_its_containers_started_keeps_their_handle(tmp_path):
    import subprocess

    from backend.models.deploy.sparkrun import LaunchError, SparkrunAdapter
    from tests.unit.test_deploy import FakeRegistry

    adapter = SparkrunAdapter(
        FakeRegistry(fx.SPARK_01, fx.SPARK_02), recipe_dir=tmp_path, binary="sh", env={})
    adapter._run = lambda argv, timeout, env=None: subprocess.CompletedProcess(
        argv, 1, _HEAD_TIMEOUT, "")
    try:
        adapter.launch(fx.pp2_plan(), fx.QWEN3_30B_A3B, "vllm", 8192, 16)
    except LaunchError as exc:
        assert str(exc) == "sparkrun exited 1"
        assert exc.cluster_id == "sparkrun_e095df78dc3f"
        assert len(exc.hosts) == 2
    else:
        raise AssertionError("a run that exited 1 launched")


def test_a_failed_run_that_printed_a_cluster_id_is_torn_down(tmp_path):
    from backend.models.deploy.sparkrun import LaunchError

    manager = make_manager(tmp_path)
    try:
        manager.adapter.fail_with = LaunchError(
            "sparkrun exited 1", raw=_HEAD_TIMEOUT,
            cluster_id="sparkrun_e095df78dc3f", hosts=["10.0.0.1", "10.0.0.2"])
        dep = manager.launch(fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 16)
        assert wait_for(lambda: manager.get(dep.deployment_id).state is S.FAILED)
        assert wait_for(lambda: "sparkrun_e095df78dc3f" in manager.adapter.stops, timeout=5.0)
    finally:
        manager.close()


def test_a_stopped_deployment_is_not_stopped_again(tmp_path):
    manager = make_manager(tmp_path)
    try:
        dep, _ = _ready(manager)
        manager.stop(dep.deployment_id)
        assert manager.get(dep.deployment_id).state is S.STOPPED
        manager.adapter.stops.clear()
        manager.stop(dep.deployment_id)
        assert manager.adapter.stops == []
    finally:
        manager.close()


# -- container names -------------------------------------------------------


def test_every_container_name_sparkrun_generates_yields_its_cluster_id():
    # sparkrun 0.2.40 orchestration/docker.py: `{id}_{solo|head|worker}` and
    # `{id}_node_{rank}`; 0.3.x ids carry a second hex run.
    for cid in ("sparkrun_c02f6a8db07f", "sparkrun_6579cd9ba54b79f5_1a209ee6d1e8"):
        for suffix in ("solo", "head", "worker", "node_0", "node_1", "node_12"):
            assert cluster_id_from_container_name("%s_%s" % (cid, suffix)) == cid


def test_names_sparkrun_did_not_make_are_not_read_as_ours():
    for name in (
        "sparkrun_c02f6a8db07f",          # no role
        "sparkrun_c02f6a8db07f_node_",    # no rank
        "sparkrun_c02f6a8db07f_vllm",     # not a role sparkrun uses
        "sparkrun_xyz_solo",              # not hex
        "derate-hermes",
        "",
        None,
    ):
        assert cluster_id_from_container_name(name) is None, name


def test_the_log_line_and_the_container_name_read_the_same_id_shape():
    cid = "sparkrun_6579cd9ba54b79f5_1a209ee6d1e8"
    assert CLUSTER_ID_RE.search("Cluster:   %s\n" % cid).group(1) == cid
    assert cluster_id_from_container_name(cid + "_node_1") == cid


def test_the_stray_survey_sees_a_multi_node_rank_container():
    """reap.py's classify reads the name first; a `_node_1` rank left behind by
    a dead multi-node launch used to stop there as "not a sparkrun container
    name", so nothing ever looked at it."""
    from backend.models.deploy.reap import ContainerFacts, classify

    cid = "sparkrun_c02f6a8db07f"
    verdict = classify(
        ContainerFacts(name=cid + "_node_1", image="img", age_s=10_000.0, running=True),
        cluster_ids_live={cid}, cluster_ids_terminal=set(),
        node_address="10.0.0.2", min_age_s=600.0,
    )
    assert verdict.cluster_id == cid
    assert verdict.reason == "a live deployment record claims it"
