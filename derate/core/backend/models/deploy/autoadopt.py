"""Background scan that recovers a derate-launched container derate lost
track of.

``manager.py``'s own ``reconcile()`` already rehydrates state for every
record still on disk after a restart -- but a record that was never written
in the first place (a store file lost before it was, a launch that raced a
restart) has nothing for reconcile to find. The container is still there,
and it still carries the launcher's labels.

This closes that gap by asking each node agent for its workload table
(``GET /agent/workloads``: every container the launcher started on that node,
read off docker's own events, with the ``io.derate.workload`` label as its
``workload_id`` and ``ephemeral`` for the ones that are not a deployment --
a links calibration, the harness -- which are never candidates) and, for a
running head rank whose workload id no deployment record holds
(``DeploymentManager.handles()``), the command docker holds for it
(``GET /agent/workloads/{id}/command?rank=0``). The label is the identity, so
"already ours" is a set lookup rather than a port match, and a port two nodes
both allocated cannot alias one node's orphan to the other's record. What is
left is identified before anything is trusted: the parsed command line's
claimed model must actually answer for itself on ``/v1/models``
(``deploy/health.py::probe`` -- the same identity check every other
deployment's health watch already relies on) before
:meth:`DeploymentManager.adopt` ever runs. A container that fails that check
is left exactly as it was found: visible as an unmanaged process
(``ResidentProcesses.tsx``), never silently claimed.

A workload is adopted on the node its head rank runs on. A multi-node plan's
other ranks are the same workload id and so are never adopted twice, but the
reconstructed plan names only the head: nothing on a rank's command line says
which other nodes it spans, and inventing that would be a guess.
"""

from __future__ import annotations

import asyncio
import logging
import shlex
import time

from backend.contracts import FitRequest, Modality, ParallelismKind, ParallelismPlan
from backend.models.Drate_infrince.agentclient import AgentClient, AgentError, fan_out

from .adopt import parse_serve_command, workload_id_from_container
from .health import probe

log = logging.getLogger(__name__)

#: How often every roster node is asked what is running on it. Short enough
#: that "auto" feels immediate; each round is one ``GET /agent/workloads``
#: per node (a dictionary read on the agent) and, only for a genuinely new
#: workload, one command read and one /v1/models call -- cheap relative to
#: the 5s deployment watch tick.
CONTAINER_AUTOADOPT_INTERVAL_S = 30.0

_AGENT_TIMEOUT_S = 5.0
_IDENTITY_TIMEOUT_S = 3.0
#: Default when a runtime's own KV dtype cannot be read off its command line
#: (none of the serve renderers expose one). Same default
#: GatewaySettings.default_kv_dtype documents for the same reason: the fit
#: gate's own kv_bytes_per_token supersedes this when it is available.
_DEFAULT_KV_DTYPE = "fp16"


class ContainerAutoAdopter:
    """Owns one background task. Construct once, ``start()``/``stop()`` around it."""

    def __init__(
        self,
        *,
        registry,
        resolver,
        fit,
        deployments,
        interval_s: float = CONTAINER_AUTOADOPT_INTERVAL_S,
        enabled: bool = True,
        agent=None,
    ) -> None:
        self._registry = registry
        self._resolver = resolver
        self._fit = fit
        self._deployments = deployments
        self._interval_s = interval_s
        self._enabled = enabled
        self._agent = agent
        self._running = False
        self._task: asyncio.Task | None = None
        #: Qwen4 workloads already declined, so the reason is logged once.
        self._declined: set[str] = set()

    def _client(self):
        """The node-agent client, built from the registry on first use so a
        test can hand in a fake and a stub registry builds nothing."""
        if self._agent is None and self._registry is not None:
            self._agent = AgentClient(self._registry, timeout_s=_AGENT_TIMEOUT_S)
        return self._agent

    async def scan_once(self) -> list[str]:
        """One round over the roster. Returns the deployment_ids newly adopted.

        Never raises: a failure reading one node, or adopting one container,
        must not stop the rest of the round.
        """
        if not self._enabled or not callable(getattr(self._deployments, "adopt", None)):
            return []
        client = self._client()
        if client is None:
            return []
        try:
            nodes = self._registry.list_nodes()
        except Exception:
            log.debug("container autoadopt: could not list nodes", exc_info=True)
            return []
        node_ids = [
            n.profile.node_id
            for n in nodes
            if getattr(getattr(n, "profile", None), "node_id", None)
            and getattr(n.profile, "address", None)
        ]
        candidates = await asyncio.to_thread(self._candidates, client, node_ids, self._known())
        adopted: list[str] = []
        for ref, row in candidates:
            deployment_id = await self._adopt_one(client, ref, row)
            if deployment_id:
                adopted.append(deployment_id)
        return adopted

    def _known(self) -> set[str]:
        """Every workload id a deployment record already holds."""
        try:
            handles = self._deployments.handles()
        except Exception:
            return set()
        return {h.get("workload_id") for h in handles.values() if h.get("workload_id")}

    def _candidates(self, client, node_ids: list[str], known: set[str]) -> list[tuple]:
        """``(NodeRef, workload row)`` for every running, non-ephemeral head
        rank on the roster that no record claims. One fan-out, one deadline;
        a node that cannot be asked contributes nothing -- never raises."""
        refs = []
        for node_id in node_ids:
            try:
                refs.extend(client.refs([node_id]))
            except AgentError:
                log.debug("container autoadopt: %s is not addressable", node_id)
        answers = fan_out(
            refs,
            lambda ref: client.get(ref, "/agent/workloads", timeout=_AGENT_TIMEOUT_S),
            deadline=time.monotonic() + _AGENT_TIMEOUT_S,
        )
        out: list[tuple] = []
        for ref, answer in zip(refs, answers):
            if isinstance(answer, Exception):
                log.debug("container autoadopt: %s: %s", ref.node_id, answer)
                continue
            status, payload = answer
            if status != 200 or not isinstance(payload, dict):
                continue
            for row in payload.get("workloads") or []:
                workload_id = workload_id_from_container(row)
                if (
                    workload_id is None
                    or row.get("ephemeral")
                    or row.get("rank") != 0
                    or row.get("state") != "running"
                    or workload_id in known
                ):
                    continue
                out.append((ref, row))
        return out

    def _command(self, client, ref, workload_id: str) -> str | None:
        """The head rank's command line as one string, or None."""
        try:
            status, payload = client.get(
                ref, f"/agent/workloads/{workload_id}/command",
                params={"rank": 0}, timeout=_AGENT_TIMEOUT_S,
            )
        except AgentError:
            return None
        argv = payload.get("argv") if status == 200 and isinstance(payload, dict) else None
        if not argv or not all(isinstance(t, str) for t in argv):
            return None
        return shlex.join(argv)

    async def _adopt_one(self, client, ref, row: dict) -> str | None:
        node_id, address = ref.node_id, ref.host
        workload_id = row["workload_id"]
        command = await asyncio.to_thread(self._command, client, ref, workload_id)
        spec = parse_serve_command(command)
        if spec is None:
            return None  # not a recognized vllm/sglang/llamacpp/tts invocation

        backend_url = "http://%s:%d/v1" % (address, spec.port)
        try:
            healthy, reason = await asyncio.to_thread(
                probe, backend_url, timeout=_IDENTITY_TIMEOUT_S, expect_model=spec.model_id
            )
        except Exception:
            log.debug("container autoadopt: identity probe failed for %s", backend_url, exc_info=True)
            return None
        if not healthy:
            # Never adopt on a miss: a mismatch (health.wrong_model(reason))
            # means someone else is on that port, and "nothing answered yet"
            # is the ordinary state of a container this build cannot
            # recognize a command from. Either way, leave it as an unmanaged
            # process for a human to look at.
            log.debug("container autoadopt: %s did not confirm %s (%s)", backend_url, spec.model_id, reason)
            return None

        try:
            shape = await asyncio.to_thread(self._resolver.resolve, spec.model_id)
        except Exception:
            log.warning("container autoadopt: could not resolve %s", spec.model_id, exc_info=True)
            return None

        if shape.qwen4_cache is not None:
            # Admission serves Qwen4 only on the proved recipe -- the image,
            # FP8 KV and options it was launched with -- and none of that is
            # readable from outside a running container. An adopted record
            # would be READY and answer every request 503, so leave it alone,
            # and say so once rather than on every scan.
            if workload_id not in self._declined:
                self._declined.add(workload_id)
                log.info(
                    "container autoadopt: %s on %s is Qwen4 and was not adopted: its image, KV "
                    "width and options cannot be verified from outside the container, so it "
                    "could not be served. Relaunch it from derate to manage it.",
                    spec.model_id, node_id,
                )
            return None

        plan = _reconstruct_plan(node_id, spec)
        req = FitRequest(
            shape=shape,
            context_length=spec.context_length,
            max_concurrent_seqs=spec.max_concurrent_seqs,
            kv_dtype=_DEFAULT_KV_DTYPE,
            plan=plan,
            runtime=spec.runtime,
        )
        try:
            nodes = self._registry.list_nodes()
        except Exception:
            nodes = []
        node_profiles = [
            n.profile for n in nodes if getattr(getattr(n, "profile", None), "node_id", None) == node_id
        ]
        if not node_profiles:
            log.debug("container autoadopt: %s left the roster mid-scan", node_id)
            return None
        try:
            fit = await asyncio.to_thread(self._fit.check, req, node_profiles, allocatable=None)
        except Exception:
            log.warning("container autoadopt: fit check failed for %s", spec.model_id, exc_info=True)
            return None

        modality = _reconstruct_modality(spec, shape)
        try:
            deployment = self._deployments.adopt(
                shape=shape,
                plan=plan,
                fit=fit,
                runtime=spec.runtime,
                served_name=spec.served_name,
                backend_url=backend_url,
                context_length=spec.context_length,
                max_concurrent_seqs=spec.max_concurrent_seqs,
                workload_id=workload_id,
                node_address=address,
                port=spec.port,
                modality=modality,
            )
        except Exception:
            log.warning("container autoadopt: could not adopt %s on %s", spec.served_name, node_id, exc_info=True)
            return None
        return deployment.deployment_id if deployment is not None else None

    async def _loop(self) -> None:
        while self._running:
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # a bad round must not kill the loop
                log.exception("container auto-adopt round failed")
            await asyncio.sleep(self._interval_s)

    async def start(self) -> None:
        """Idempotent. A no-op when disabled, so callers need not check first."""
        if not self._enabled or self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="deploy-container-autoadopt")

    async def stop(self) -> None:
        self._running = False
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


def _reconstruct_plan(node_id: str, spec) -> ParallelismPlan:
    if spec.tensor_parallel > 1:
        kind = ParallelismKind.TENSOR
    elif spec.pipeline_parallel > 1:
        kind = ParallelismKind.PIPELINE
    elif spec.expert_parallel:
        kind = ParallelismKind.EXPERT
    else:
        kind = ParallelismKind.SINGLE_NODE
    flags = "--tensor-parallel-size %d, --pipeline-parallel-size %d" % (
        spec.tensor_parallel,
        spec.pipeline_parallel,
    )
    if spec.expert_parallel:
        flags += ", --enable-expert-parallel"
    return ParallelismPlan(
        kind=kind,
        tensor_parallel=spec.tensor_parallel,
        pipeline_parallel=spec.pipeline_parallel,
        # vLLM couples expert-parallel degree to tensor-parallel degree when
        # the flag is on; the command line carries no separate number for it.
        expert_parallel=spec.tensor_parallel if spec.expert_parallel else 1,
        data_parallel=1,
        node_ids=[node_id],
        reason=(
            "reconstructed from a container already running on %s, not "
            "decided by the planner -- this coordinator never launched it. "
            "Observed %s." % (node_id, flags)
        ),
        measured_link_gbps=0.0,
        rejected=[],
    )


def _reconstruct_modality(spec, shape) -> Modality:
    """Best-effort. The command line does not distinguish a chat model from
    an embedding one -- both are an ordinary `vllm serve` -- so that
    distinction is not attempted here and an adopted embedding model is
    reported as TEXT until something else identifies it."""
    if spec.runtime == "tts":
        return Modality.SPEECH
    if getattr(shape, "is_encoder_decoder", False):
        return Modality.TRANSCRIPTION
    return Modality.TEXT
