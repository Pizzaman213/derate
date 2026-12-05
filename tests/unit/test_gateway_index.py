"""The route index and a deployment's READY.

The index is rebuilt at most once per `index_ttl_s`, and it holds a launching
deployment in `pending`. A client that waited for READY and asked at once was
answered 503 "not ready to serve. Current state: ready" until the next rebuild
-- found by the stub-engine type sweep (`tests/Drate_infrince.py --types`).
"""

from __future__ import annotations

from backend.contracts import DeploymentState
from backend.serving.gateway.settings import GatewaySettings
from tests.unit.test_gateway import FakeDeployments, make_deployment, make_router


def test_a_deployment_that_turns_ready_is_routable_before_the_ttl_runs_out():
    dep = make_deployment("d-new", "fresh", backend_url="http://n/v1", state=DeploymentState.LAUNCHING)
    router, _, _ = make_router(
        deployments=FakeDeployments([dep]),
        settings=GatewaySettings(index_ttl_s=3600.0),
    )
    assert "fresh" not in router.index().targets
    assert "fresh" in router.index().pending

    dep.state = DeploymentState.READY

    assert "fresh" in router.index().targets


def test_a_switched_off_deployment_does_not_force_a_rebuild_per_request():
    """Pending-but-READY is also what `serving: false` looks like; only one
    that could actually route is a reason to rebuild."""
    dep = make_deployment("d-off", "off", backend_url="http://o/v1", serving=False)
    router, _, _ = make_router(
        deployments=FakeDeployments([dep]),
        settings=GatewaySettings(index_ttl_s=3600.0),
    )
    first = router.index()
    assert router.index() is first
