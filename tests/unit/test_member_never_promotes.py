"""A machine holding a member's agent token never makes itself a coordinator.

Role ``auto`` used to fall through to "nobody answered, so coordinate" for any
node, including a joined worker restarting while its coordinator rebooted. It
then minted a cluster and overwrote the agent token in cluster.json, splitting
the subnet and locking itself out of the cluster it belonged to.
"""

from __future__ import annotations

import asyncio
import json

from backend.cluster.registry.bootstrap import resolve_role
from backend.cluster.registry.config import RegistryConfig
from backend.cluster.registry.identity import save_agent_credential
from backend.cluster.registry.startup import recover_credentials
from tests.fixtures import SPARK_02

AGENT_URL = "http://10.0.0.12:8081"


async def _no_peers(*a, **k):
    return []


def test_a_joined_worker_is_never_promoted_when_its_coordinator_is_away(tmp_path):
    save_agent_credential(tmp_path, "c-home", "member-agent-token")
    config = recover_credentials(RegistryConfig(data_dir=tmp_path))
    decision = asyncio.run(resolve_role(config, SPARK_02, AGENT_URL, browse=_no_peers))
    assert decision.role == "worker"
    assert not decision.joined and decision.coordinator_url is None
    assert "agent token" in decision.reason
    # Nothing was minted over the member's credential.
    stored = json.loads((tmp_path / "cluster.json").read_text())
    assert stored == {"cluster_id": "c-home", "agent_token": "member-agent-token"}


def test_a_former_member_still_coordinates_when_told_to(tmp_path):
    save_agent_credential(tmp_path, "c-home", "member-agent-token")
    config = recover_credentials(RegistryConfig(role="coordinator", data_dir=tmp_path))
    decision = asyncio.run(resolve_role(config, SPARK_02, AGENT_URL, browse=_no_peers))
    assert decision.role == "coordinator"


def test_a_fresh_machine_still_becomes_the_coordinator(tmp_path):
    config = recover_credentials(RegistryConfig(data_dir=tmp_path))
    decision = asyncio.run(resolve_role(config, SPARK_02, AGENT_URL, browse=_no_peers))
    assert decision.role == "coordinator"
