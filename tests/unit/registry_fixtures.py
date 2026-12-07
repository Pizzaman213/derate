"""Shared registry profiles, scripted peer transport and isolated builders.

Builders return fresh clients/registries; no roster or telemetry state is shared
between tests. This module contains no collected tests.
"""

from __future__ import annotations

import asyncio

from backend.contracts import (
    DeviceClass, GB10_ADDRESSABLE, GB10_MEM_BANDWIDTH, GB10_TOTAL_MEMORY,
    NodeProfile,
)
from backend.cluster.registry import ProbeFailed, Registry, RegistryConfig, joinproof
from backend.cluster.registry.serde import profile_to_dict

RTX5090_ROWS = [["NVIDIA GeForce RTX 5090", "32607", "575.57.08", "12.0"]]


def run(coro):
    """Run one coroutine. Avoids a hard dependency on pytest-asyncio."""
    return asyncio.run(coro)


GB10_ROWS = [["NVIDIA GB10", "[N/A]", "580.173.02", "12.1"]]
RTX3090_ROWS = [["NVIDIA GeForce RTX 3090", "24576", "550.54.14", "8.6"]]
GIB = 1024**3

# Measured on a real DGX Spark under load: llama-server resident on the GPU,
# a desktop session in the same pool, and the kernel already swapping.
REAL_SPARK_POOL_TOTAL = 121 * GIB
REAL_SPARK_AVAILABLE = int(24.3 * GIB)
REAL_SPARK_GPU_MIB = 70331  # what --query-compute-apps reports


def fake_host_memory(monkeypatch, total, available, swap_used=0):
    from backend.cluster.registry.telemetry import HostMemory

    monkeypatch.setattr(
        "backend.cluster.registry.telemetry.read_host_memory",
        lambda: HostMemory(total=total, available=available, swap_used=swap_used),
    )


def _async_value(value):
    """A stand-in for an async reader that always answers the same thing."""

    async def reader():
        return value

    return reader


def make_profile(node_id: str = "spark-01", **overrides) -> NodeProfile:
    base = dict(
        node_id=node_id,
        hostname=node_id,
        address="10.0.0.11",
        device_class=DeviceClass.GB10,
        gpu_name="NVIDIA GB10",
        gpu_count=1,
        total_memory=GB10_TOTAL_MEMORY,
        addressable_memory=GB10_ADDRESSABLE,
        memory_bandwidth_gbps=GB10_MEM_BANDWIDTH,
        compute_capability="12.1",
        driver_version="580.173.02",
    )
    base.update(overrides)
    return NodeProfile(**base)


class FakeClient:
    """Stands in for other nodes' agents. Routes on the URL suffix."""

    def __init__(self) -> None:
        self.profiles: dict[str, dict] = {}
        self.telemetry: dict[str, dict] = {}
        self.down: set[str] = set()
        self.join_responses: dict[str, dict] = {}
        self.join_rejects: set[str] = set()
        self.posts: list[tuple[str, dict]] = []
        self.headers: list[dict | None] = []
        # agent_url -> extra keys to merge into that node's /agent/health.
        # The real endpoint carries the node's build, which is how the
        # coordinator learns it without a call of its own.
        self.health_bodies: dict[str, dict] = {}

    def serve(self, agent_url: str, profile: NodeProfile) -> None:
        self.profiles[agent_url.rstrip("/")] = profile_to_dict(profile)

    def kill(self, agent_url: str) -> None:
        self.down.add(agent_url.rstrip("/"))

    def revive(self, agent_url: str) -> None:
        self.down.discard(agent_url.rstrip("/"))

    async def get_json(
        self, url: str, timeout: float, headers: dict | None = None
    ) -> dict:
        for suffix in ("/agent/profile", "/agent/telemetry", "/agent/health"):
            if url.endswith(suffix):
                base = url[: -len(suffix)]
                break
        else:
            raise ProbeFailed(f"unroutable {url}")
        if base in self.down:
            raise ProbeFailed(f"unreachable {url}")
        if suffix == "/agent/profile":
            if base not in self.profiles:
                raise ProbeFailed(f"no agent at {base}")
            return self.profiles[base]
        if suffix == "/agent/telemetry":
            return self.telemetry.get(base, {"available": False})
        if base not in self.profiles:
            raise ProbeFailed(f"no agent at {base}")
        # The real /agent/health names the node answering, which is how a
        # reachability check tells "reached it" from "reached something else".
        body = {"status": "ok", "node_id": self.profiles[base]["node_id"]}
        body.update(self.health_bodies.get(base, {}))
        return body

    async def post_json(
        self, url: str, payload: dict, timeout: float, headers: dict | None = None
    ) -> dict:
        self.posts.append((url, payload))
        self.headers.append(headers)
        if url.endswith("/agent/reach"):
            return self._reach(url, payload)
        base = url.replace("/api/nodes/join", "")
        if base in self.join_rejects:
            raise ProbeFailed(f"POST {url} failed: 403 Forbidden")
        return self.join_responses.get(
            base, {"node_id": payload["profile"]["node_id"], "cluster_id": "c-test", "status": "candidate"}
        )

    def _reach(self, url: str, payload: dict) -> dict:
        """Stand in for one node's agent dialling another.

        The asking node has to be up for us to ask it at all, so an asker in
        `down` raises -- that is a coordinator-to-asker failure, and the
        registry reports it as one.
        """
        asker = url[: -len("/agent/reach")]
        if asker in self.down:
            raise ProbeFailed(f"POST {url} failed: unreachable")
        target = str(payload.get("url", "")).rstrip("/")
        if target in self.down or target not in self.profiles:
            return {"ok": False, "url": target, "error": f"unreachable {target}"}
        return {
            "ok": True,
            "url": target,
            "ms": 1.5,
            "answered_as": self.profiles[target]["node_id"],
        }


def join_proof(registry, token, profile, agent_url):
    """What a worker holding ``token`` sends: a proof, never the token."""
    if not token:
        return None
    return joinproof.make(token, profile.node_id, agent_url, registry._clock())


def make_registry(tmp_path, client=None, local=None, token="tok-123") -> Registry:
    config = RegistryConfig(data_dir=tmp_path, token=token, agent_port=8081)
    return Registry(config=config, local_profile=local, client=client or FakeClient())
