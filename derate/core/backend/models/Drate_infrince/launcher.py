"""The coordinator's launcher: start, watch, read and stop a model on its nodes.

Every operation uses node-agent HTTP with one deadline per fan-out, never
coordinator-local Docker or SSH. Launch refuses, prepares image/weights,
allocates ports, resolves GGUF paths, renders ranks, posts them and returns
the handle. Partial starts are torn down before a refusal escapes.

Liveness is three-valued and the head decides: ``None`` is a node that could
not be asked, never ``False``.
"""

from __future__ import annotations

import dataclasses
import logging
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from backend.cluster.registry.net import valid_host
from backend.contracts import (
    guardrail_for,
    EngineOptions,
    ModelShape,
    NodeProfile,
    ParallelismPlan,
    SpeculativeSpec,
)
from backend.models.fit import qwen4_cache as _qwen4

from . import cluster, prepare
from . import command as _command
from .agentclient import (
    AGENT_FANOUT_LIMIT,
    OLD_BUILD,
    AgentClient,
    AgentError,
    LogStream,
    NodeRef,
    error_message,
    fan_out,
    is_old_build,
)
from .command import RUNNING_STATES, WorkloadStart
from .engines import EngineSpec, functions, spec_for
from .images import ImageChoice, choice_for
from .pins import UNPINNED
from .platform import derive, platform_refusal

logger = logging.getLogger(__name__)

__all__ = [
    "AGENT_FANOUT_LIMIT",
    "BASE_PORT",
    "LaunchError",
    "LaunchResult",
    "Launcher",
    "LogStream",
    "OOM_SIGNATURES",
    "backend_origin",
    "default_served_name",
    "is_oom",
]

#: Where the head node starts looking for the engine's port.
BASE_PORT = 8100
#: torch's rendezvous and vLLM's data-parallel RPC port, first candidates.
MASTER_PORT_START = 25000
DP_RPC_PORT_START = 13345
#: How long one ``POST /agent/workloads`` may take: ``docker create`` on a
#: daemon still unpacking a layer (``host.CREATE_TIMEOUT_S``) plus the start.
START_TIMEOUT_S = 150.0
#: The preview renders a real :class:`WorkloadStart`, which needs real ids.
PREVIEW_WORKLOAD_ID = "dw-000000000000"
PREVIEW_DEPLOYMENT_ID = "preview"

#: Signatures that mean the runtime ran out of memory rather than failing for
#: some ordinary reason. Used to tag the calibration event the fit calculator wants.
OOM_SIGNATURES = (
    "out of memory",
    "cuda error: out of memory",
    "torch.outofmemoryerror",
    "no available memory for the cache blocks",
    "cuda_error_out_of_memory",
    "killed process",  # the OOM killer
    "oom-kill",
    # vLLM refusing to start at all, which is a memory refusal that never says
    # "out of memory": "Free memory on device cuda:0 (49.56/121.69 GiB) on
    # startup is less than desired GPU memory utilization (0.9, 109.52 GiB)".
    # Read off a real failed launch on a GB10, and exactly the miss the fit
    # gate wants told about -- the static ceiling said the model fit, and less
    # than half the pool was actually free because the OS shares it. Without
    # this the launch was tagged an ordinary failure and the fit calculator
    # learned nothing from the one case it is calibrated by.
    "is less than desired gpu memory utilization",
)


class LaunchError(RuntimeError):
    """A launch that did not produce a usable backend.

    Carries the agent's own words in ``raw`` so they can go into
    ``Deployment.last_error`` unedited; a failure's evidence is kept.
    """

    def __init__(self, message: str, *, raw: str = "", oom: bool = False) -> None:
        super().__init__(message)
        self.raw = raw
        self.oom = oom


@dataclass(frozen=True)
class LaunchResult:
    workload_id: str  # dw-<hex>, the handle for every later call
    head_host: str
    backend_url: str  # OpenAI-compatible base URL, ends in /v1
    port: int
    hosts: list[str]
    ranks: list[dict[str, Any]]  # {node_id, host, rank, container, gpu_ids}
    image: str
    image_id: str | None
    engine_version: str
    rendezvous: "_command.Rendezvous | None"
    starts: list[WorkloadStart]
    argv: list[str]  # rank 0's command, for the record
    raw: str = field(repr=False, default="")


def backend_origin(backend_url: str) -> str:
    """`http://h:8100/v1` -> `http://h:8100`. Health lives at the origin."""
    return backend_url[: -len("/v1")] if backend_url.endswith("/v1") else backend_url.rstrip("/")


def is_oom(text: str) -> bool:
    low = text.lower()
    return any(sig in low for sig in OOM_SIGNATURES)


def default_served_name(shape: ModelShape) -> str:
    """`openai/gpt-oss-120b` -> `gpt-oss-120b`. What clients pass as "model"."""
    tail = shape.model_id.rsplit("/", 1)[-1]
    return tail.split(":", 1)[0] or shape.model_id


class Launcher:
    """Launches through the node agents. ``registry`` answers ``get_node``,
    ``list_nodes``, ``agent_urls`` and ``agent_token``; None (tests, the stub
    manager) renders previews and refuses to launch. ``pins`` is the
    `EnginePinStore`: the image a node gets and the version a handle records
    come from it (None: the catalog alone, ``"unpinned"``)."""

    def __init__(
        self,
        registry: Any = None,
        *,
        agent: AgentClient | None = None,
        pins: Any = None,
        base_port: int = BASE_PORT,
        launch_timeout_s: float = 1800.0,
        stop_timeout_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        image_for: Callable[[EngineSpec, NodeProfile | None], str] | None = None,
    ) -> None:
        self.registry = registry
        self.agent = agent if agent is not None else AgentClient(registry)
        self.pins = pins
        self.base_port = base_port
        self.launch_timeout_s = launch_timeout_s
        self.stop_timeout_s = stop_timeout_s
        self._clock = clock
        self._sleep = sleep
        self._image_override = image_for
        #: workload_id -> the refs it was launched on, head first.
        self._nodes: dict[str, list[NodeRef]] = {}

    # -- hosts and images ------------------------------------------------------

    def hosts_for(self, node_ids: Sequence[str]) -> list[str]:
        """node_id -> the address the engine is reached on. Order is kept: the
        planner decided which node is the head."""
        hosts: list[str] = []
        for node_id in node_ids:
            profile = self._profile(node_id)
            # A node_id the registry does not know is used verbatim: node ids
            # are hostnames in practice, so this is the useful fallback.
            host = profile.address if profile is not None else node_id
            if not valid_host(host):
                raise ValueError(
                    f"node {node_id} has no usable address ({host!r}); refusing to launch"
                )
            hosts.append(host)
        return hosts

    def _profile(self, node_id: str) -> NodeProfile | None:
        if self.registry is None:
            return None
        state = self.registry.get_node(node_id)
        return state.profile if state is not None else None

    def _image_choice(self, spec: EngineSpec, profile: NodeProfile | None) -> ImageChoice:
        """The image a launch on *spec* runs on *profile*'s machine and where
        it came from: the env override, the pin verified for its platform,
        else the catalog (`images.choice_for`). A node whose platform cannot
        be derived, or that no row covers, gets the engine's default here --
        `launch` has already refused it by then (`platform_refusal`), so that
        answer is only ever what a preview shows."""
        if self._image_override is not None:
            return ImageChoice(self._image_override(spec, profile), "override")
        platform = derive(profile) if profile is not None else None
        return choice_for(spec, None if isinstance(platform, str) else platform, pins=self.pins)

    def image_for(self, runtime: str, node_ids: Sequence[str]) -> str:
        """The image a launch of *runtime* on *node_ids* would run, decided by
        the head node. What the manager records before the launch."""
        try:
            spec = spec_for(runtime)
        except ValueError:
            return ""
        head = self._profile(node_ids[0]) if node_ids else None
        return self._image_choice(spec, head).image

    def image_id_for(self, image: str, node_ids: list[str]) -> str:
        """Which build *image* is on the selected node, never local Docker. One
        the node does not hold is the build its digest names, which a launch
        pulls; a tag alone says nothing about what a pull would bring."""
        try:
            refs = self.agent.refs(node_ids)
            row = self.agent.images_present(refs[0], [image]).get(image, {}) if refs else {}
        except AgentError as exc:
            raise ValueError(str(exc)) from exc
        ident = row.get("image_id") if row.get("present") else image.partition("@")[2]
        if not ident:
            why = "gave no id for it" if row.get("present") else "does not hold it, and a tag does not say what a pull brings"
            raise ValueError(f"Which build is {image}? {', '.join(node_ids)} {why}. "
                             "Pin its row in Settings -> Engines, which pulls and reads it.")
        return ident

    def _qualify_qwen4(self, ctx: "_command.LaunchContext") -> str | None:
        if ctx.shape.qwen4_cache is None:
            return None
        ident = self.image_id_for(ctx.image, list(ctx.plan.node_ids))
        _qwen4.require_qwen4_launch(
            ctx.shape, ctx.plan, ctx.engine.name, ident, ctx.kv_dtype,
            ctx.engine_options, ctx.speculative, ctx.speculative_tokens,
            ctx.extra_args, ctx.custom_command,
        )
        allocation = _qwen4.qwen4_allocation(
            ctx.shape, ctx.plan, ctx.context_length, ctx.max_concurrent_seqs, ctx.kv_dtype,
        )
        if ctx.nccl_env:
            raise ValueError("Qwen4 requires no environment overrides")
        # vLLM is handed the reservation as --kv-cache-memory-bytes and it has
        # to be the approved one. SGLang has no such flag (its cache is
        # --mem-fraction-static of what is free), so there is nothing of its
        # to compare.
        if ctx.engine.name == "vllm" and ctx.kv_cache_memory_bytes != allocation.total_bytes:
            raise ValueError("Qwen4 requires the exact physical KV reservation and no environment overrides")
        return ident

    def _pinned_image_id(self, runtime: str) -> str | None:
        """The image id the current pin verified, for the check in
        `prepare.prepare_node`; None when unpinned or unrecorded."""
        if self.pins is None:
            return None
        current, _ = self.pins.get(runtime)
        return current.image_id if current is not None else None

    def engine_version(self, runtime: str) -> str:
        """What a launch of *runtime* records: the pin's version or ``"unpinned"``."""
        return self.pins.engine_version_for(runtime) if self.pins is not None else UNPINNED

    def version(self) -> str | None:
        """The vllm pin's engine version; None while nothing is pinned."""
        if self.pins is None:
            return None
        current, _ = self.pins.get("vllm")
        return current.engine_version if current is not None else None

    # -- rendering ---------------------------------------------------------------

    def _context(
        self,
        plan: ParallelismPlan,
        shape: ModelShape,
        runtime: str,
        ctx: int,
        max_seqs: int,
        *,
        served_name: str | None,
        port: int | None,
        gpu_memory_utilization: float | None,
        kv_cache_memory_bytes: int | None,
        speculative: SpeculativeSpec | None,
        extra_args: tuple[str, ...],
        custom_command: tuple[str, ...],
        enforce_eager: bool,
        cudagraph_capture_sizes: tuple[int, ...] | None,
        kv_dtype: str | None,
        quantization: str | None,
        nccl_env: Mapping[str, str] | None,
        runtime_api_key: str | None,
        revision: str | None,
        speculative_tokens: int,
        trust_remote_code: bool,
        engine_options: EngineOptions,
        original_window: int | None,
        image: str | None,
        workload_id: str,
        deployment_id: str,
        engine_version: str,
    ) -> "_command.LaunchContext":
        spec = spec_for(runtime)
        hosts = self.hosts_for(plan.node_ids)
        head = self._profile(plan.node_ids[0]) if plan.node_ids else None
        choice = self._image_choice(spec, head)
        return _command.LaunchContext(
            shape=shape,
            plan=plan,
            engine=spec,
            context_length=ctx,
            max_concurrent_seqs=max_seqs,
            served_name=served_name or default_served_name(shape),
            port=port if port is not None else self.base_port,
            gpu_memory_utilization=(
                gpu_memory_utilization if gpu_memory_utilization is not None else guardrail_for(head)
            ),
            kv_cache_memory_bytes=kv_cache_memory_bytes,
            speculative=speculative,
            extra_args=tuple(extra_args),
            custom_command=tuple(custom_command),
            enforce_eager=enforce_eager,
            cudagraph_capture_sizes=cudagraph_capture_sizes,
            kv_dtype=kv_dtype,
            quantization=quantization,
            nccl_env=tuple(sorted((nccl_env or {}).items())),
            runtime_api_key=runtime_api_key,
            revision=revision,
            speculative_tokens=speculative_tokens,
            trust_remote_code=trust_remote_code,
            engine_options=engine_options,
            original_window=original_window,
            image=image or choice.image,
            image_source="request" if image else choice.source,
            engine_version=engine_version,
            hosts=tuple(hosts),
            deployment_id=deployment_id,
            workload_id=workload_id,
            ple_tables=_qwen4.ple_tables_at(shape, spec.name, head),
        )

    def preview(
        self,
        plan: ParallelismPlan,
        shape: ModelShape,
        runtime: str,
        ctx: int,
        max_seqs: int,
        *,
        served_name: str | None = None,
        port: int | None = None,
        gpu_memory_utilization: float | None = None,
        kv_cache_memory_bytes: int | None = None,
        speculative: SpeculativeSpec | None = None,
        extra_args: tuple[str, ...] = (),
        custom_command: tuple[str, ...] = (),
        enforce_eager: bool = False,
        cudagraph_capture_sizes: tuple[int, ...] | None = None,
        kv_dtype: str | None = None,
        quantization: str | None = None,
        nccl_env: Mapping[str, str] | None = None,
        runtime_api_key: str | None = None,
        revision: str | None = None,
        speculative_tokens: int = 0,
        trust_remote_code: bool = False,
        engine_options: EngineOptions = EngineOptions(),
        original_window: int | None = None,
        image: str | None = None,
    ) -> list[WorkloadStart]:
        """Render the launch, using placeholder ports. Qwen4 also verifies the
        selected node's image identity; ordinary previews ask no agent."""
        launch_ctx = self._context(
            plan, shape, runtime, ctx, max_seqs,
            served_name=served_name, port=port,
            gpu_memory_utilization=gpu_memory_utilization,
            kv_cache_memory_bytes=kv_cache_memory_bytes, speculative=speculative,
            extra_args=extra_args, custom_command=custom_command,
            enforce_eager=enforce_eager, cudagraph_capture_sizes=cudagraph_capture_sizes,
            kv_dtype=kv_dtype, quantization=quantization, nccl_env=nccl_env,
            runtime_api_key=runtime_api_key, revision=revision,
            speculative_tokens=speculative_tokens, trust_remote_code=trust_remote_code,
            engine_options=engine_options, original_window=original_window, image=image,
            workload_id=PREVIEW_WORKLOAD_ID, deployment_id=PREVIEW_DEPLOYMENT_ID,
            engine_version=self.engine_version(runtime),
        )
        ident = self._qualify_qwen4(launch_ctx)
        if ident is not None and not launch_ctx.image.endswith(ident):
            launch_ctx = dataclasses.replace(launch_ctx, image=ident)
        if len(launch_ctx.hosts) > 1:
            head = launch_ctx.hosts[0]
            launch_ctx = dataclasses.replace(
                launch_ctx,
                rendezvous=_command.Rendezvous(
                    master_addr=head, master_port=MASTER_PORT_START,
                    dp_address=head, dp_rpc_port=DP_RPC_PORT_START,
                ),
            )
        return [start for _, start in cluster.plan_ranks(launch_ctx)]

    # -- launching -----------------------------------------------------------------

    def launch(
        self,
        plan: ParallelismPlan,
        shape: ModelShape,
        runtime: str,
        ctx: int,
        max_seqs: int,
        *,
        served_name: str | None = None,
        port: int | None = None,
        gpu_memory_utilization: float | None = None,
        kv_cache_memory_bytes: int | None = None,
        speculative: SpeculativeSpec | None = None,
        on_output: Callable[[str], None] | None = None,
        on_progress: Callable[[Any], None] | None = None,
        extra_args: tuple[str, ...] = (),
        custom_command: tuple[str, ...] = (),
        enforce_eager: bool = False,
        cudagraph_capture_sizes: tuple[int, ...] | None = None,
        kv_dtype: str | None = None,
        quantization: str | None = None,
        nccl_env: Mapping[str, str] | None = None,
        runtime_api_key: str | None = None,
        revision: str | None = None,
        speculative_tokens: int = 0,
        trust_remote_code: bool = False,
        engine_options: EngineOptions = EngineOptions(),
        original_window: int | None = None,
        image: str | None = None,
        deployment_id: str = "",
    ) -> LaunchResult:
        """Start the model on every node of *plan*. ``LaunchError`` on
        anything short of every rank accepted; nothing started is left behind.

        *on_output* gets one line per change of what the nodes are doing, so
        the record's launch log reads the way it did; *on_progress* gets the
        same as a ``LaunchProgress`` with ``source="launcher"``.
        """
        workload_id = "dw-" + secrets.token_hex(6)
        # 1. Refuse before anything starts.
        if not plan.node_ids:
            raise LaunchError("the plan names no nodes")
        refusal = cluster.placement_refusal(plan)
        if refusal:
            raise LaunchError(refusal)
        for node_id in plan.node_ids:
            profile = self._profile(node_id)
            said = platform_refusal(runtime, profile, pins=self.pins) if profile is not None else None
            if said:
                raise LaunchError(said)
        try:
            refs = self.agent.refs(plan.node_ids)
        except AgentError as exc:
            raise LaunchError(str(exc)) from exc
        head = refs[0]
        try:
            launch_ctx = self._context(
                plan, shape, runtime, ctx, max_seqs,
                served_name=served_name, port=port,
                gpu_memory_utilization=gpu_memory_utilization,
                kv_cache_memory_bytes=kv_cache_memory_bytes, speculative=speculative,
                extra_args=extra_args, custom_command=custom_command,
                enforce_eager=enforce_eager, cudagraph_capture_sizes=cudagraph_capture_sizes,
                kv_dtype=kv_dtype, quantization=quantization, nccl_env=nccl_env,
                runtime_api_key=runtime_api_key, revision=revision,
                speculative_tokens=speculative_tokens, trust_remote_code=trust_remote_code,
                engine_options=engine_options, original_window=original_window, image=image,
                workload_id=workload_id,
                deployment_id=deployment_id or workload_id,
                engine_version=self.engine_version(runtime),
            )
            approved_image_id = self._qualify_qwen4(launch_ctx)
            # The command's own grammar, before a single byte is pulled: a
            # refusal here is the same sentence render would give at step 5.
            _command.check_context(launch_ctx)
        except ValueError as exc:
            raise LaunchError(str(exc)) from exc

        report = prepare.Reporter(on_output, on_progress)
        deadline = self._clock() + self.launch_timeout_s

        # 2. Image and weights on every node at once. Said before the first
        # agent call: a cached image and cached weights make this phase a
        # second long, and a stepper that never showed it reads as a launch
        # that skipped a step rather than one that had nothing to do.
        weights = prepare.weights_request(shape.model_id, revision)
        # What a chosen function loads beside the model (a draft, an encoder).
        extras = {
            name: (f.repo, f.revision, [f.file])
            for name, f in functions.files(launch_ctx.engine, shape.model_id, launch_ctx.engine_options.functions)
        }
        report.progress(
            "preparing",
            f"checking {launch_ctx.image} and {shape.model_id} on "
            f"{', '.join(r.node_id for r in refs)}",
        )
        pinned_image_id = self._pinned_image_id(runtime)
        prepared = self._fan_out(
            refs,
            lambda ref: prepare.prepare_node(
                self.agent, ref, launch_ctx, weights,
                arch=self._arch(ref.node_id), deadline=deadline, report=report,
                clock=self._clock, sleep=self._sleep, pinned_image_id=pinned_image_id,
                extras=list(extras.values()),
            ),
            within=self.launch_timeout_s,
        )
        for ref, outcome in zip(refs, prepared):
            if isinstance(outcome, Exception):
                raise LaunchError(_said(ref, outcome)) from outcome
        image_id = prepared[0]
        if approved_image_id is not None:
            # A node that had to pull names the build by its own store's id.
            if not all(_qwen4.qwen4_image_approved(runtime, ident) for ident in prepared):
                raise LaunchError("Qwen4 prepared image identity changed: the pull brought " + ", ".join(i or "one the node could not name" for i in prepared))
            launch_ctx = dataclasses.replace(launch_ctx, image=image_id)

        # 3. Ports, picked by the node that binds them.
        chosen_port = self._free_port(head, launch_ctx.port)
        rendezvous = None
        if len(refs) > 1:
            rendezvous = _command.Rendezvous(
                master_addr=head.host,
                master_port=self._free_port(head, MASTER_PORT_START),
                dp_address=head.host,
                dp_rpc_port=self._free_port(head, DP_RPC_PORT_START),
            )

        # 4. A GGUF's path inside the cache, the same on every node.
        def in_container(wanted: prepare.WeightsRequest) -> str:
            return prepare.gguf_container_path(
                self.agent, refs, wanted, deadline=self._clock() + self.stop_timeout_s, clock=self._clock)

        model_path, function_paths = None, ()
        if weights[2]:
            try:
                model_path = in_container(weights)
                function_paths = tuple((name, in_container(wanted)) for name, wanted in extras.items())
            except (AgentError, ValueError) as exc:
                raise LaunchError(str(exc)) from exc

        # 5. One start per node.
        launch_ctx = dataclasses.replace(
            launch_ctx, port=chosen_port, rendezvous=rendezvous,
            model_path_in_container=model_path, function_paths=function_paths,
        )
        try:
            starts = cluster.plan_ranks(launch_ctx)
        except ValueError as exc:
            raise LaunchError(str(exc)) from exc

        # 6. Post them all; the first refusal tears the rest down.
        report.progress(
            "loading", f"starting {len(starts)} container(s) on {', '.join(r.host for r in refs)}"
        )
        posted = self._fan_out(
            list(zip(refs, starts)),
            lambda item: self.agent.post(
                item[0], "/agent/workloads", item[1][1].to_dict(), timeout=START_TIMEOUT_S
            ),
            within=START_TIMEOUT_S,
        )
        ranks: list[dict[str, Any]] = []
        failure: str | None = None
        raw = ""
        started: list[NodeRef] = []
        for ref, (_, start), outcome in zip(refs, starts, posted):
            if isinstance(outcome, Exception):
                failure = failure or _said(ref, outcome)
                continue
            status, payload = outcome
            if status == 202 and isinstance(payload, dict):
                started.append(ref)
                ranks.append({
                    "node_id": ref.node_id, "host": ref.host, "rank": start.rank,
                    "container": payload.get("container"), "gpu_ids": start.gpu_ids,
                })
                continue
            if failure is None:
                if is_old_build(status, payload):
                    failure = f"{ref.node_id}: {OLD_BUILD}"
                else:
                    raw = error_message(payload)
                    failure = f"{ref.node_id}: refused rank {start.rank}: {raw}"
        if failure is not None:
            if started:
                self._fan_out(
                    started,
                    lambda ref: self.agent.delete(
                        ref, f"/agent/workloads/{workload_id}", params={"grace": 0}
                    ),
                    within=self.stop_timeout_s,
                )
            raise LaunchError(failure, raw=raw, oom=is_oom(raw))

        # 7. The handle.
        self._nodes[workload_id] = list(refs)
        return LaunchResult(
            workload_id=workload_id,
            head_host=head.host,
            backend_url=f"http://{head.host}:{chosen_port}/v1",
            port=chosen_port,
            hosts=[r.host for r in refs],
            ranks=ranks,
            image=launch_ctx.image,
            image_id=image_id,
            engine_version=launch_ctx.engine_version,
            rendezvous=rendezvous,
            starts=[start for _, start in starts],
            argv=list(starts[0][1].argv),
        )

    def _arch(self, node_id: str) -> str:
        profile = self._profile(node_id)
        return profile.arch if profile is not None else ""

    def _free_port(self, ref: NodeRef, start: int) -> int:
        try:
            status, payload = self.agent.get(ref, "/agent/ports/free", params={"start": start})
        except AgentError as exc:
            raise LaunchError(str(exc)) from exc
        if is_old_build(status, payload):
            raise LaunchError(f"{ref.node_id}: {OLD_BUILD}")
        if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("port"), int):
            raise LaunchError(f"{ref.node_id}: {error_message(payload)}")
        return payload["port"]

    # -- inspection and teardown ---------------------------------------------------

    def _refs_for(self, workload_id: str, hosts: Sequence[str] | None) -> list[NodeRef] | None:
        """The nodes a workload runs on, head first: remembered from launch, or
        rebuilt from the record's hosts after a restart. None when unknown."""
        refs = self._nodes.get(workload_id)
        if refs is None and hosts:
            refs = self.agent.refs_for_hosts(list(hosts))
            if refs is not None:
                self._nodes[workload_id] = refs
        return refs

    def is_running(
        self, workload_id: str, *, hosts: Sequence[str] | None = None, timeout: float = 10.0
    ) -> bool | None:
        """Three-valued. None is a node that could not be asked -- absence of
        evidence, never evidence of death."""
        refs = self._refs_for(workload_id, hosts)
        if not refs:
            return None
        answers = self._fan_out(
            refs,
            lambda ref: self.agent.get(ref, f"/agent/workloads/{workload_id}", timeout=timeout),
            within=timeout,
        )
        if any(isinstance(a, Exception) for a in answers):
            return None
        status, payload = answers[0]
        if status == 404:
            # The agent drops a removed rank's row; a bare 404 is an agent that
            # cannot answer at all.
            return None if is_old_build(status, payload) else False
        if status >= 500:
            # 503 `docker_unavailable`: the node's docker is down, so the agent
            # has not looked. Nothing looked, so nothing is known.
            return None
        if status != 200 or not isinstance(payload, dict):
            return None
        head_rank = next(
            (r for r in payload.get("ranks") or [] if isinstance(r, dict) and r.get("rank") == 0),
            None,
        )
        if head_rank is None:
            return False
        return head_rank.get("state") in RUNNING_STATES

    def logs(
        self,
        workload_id: str,
        *,
        hosts: Sequence[str] | None = None,
        tail: int = 200,
        timeout: float = 10.0,
    ) -> str:
        """The head rank's log tail; "" on any failure, because the caller is
        already reporting one."""
        refs = self._refs_for(workload_id, hosts)
        if not refs:
            return ""
        return self._tail(refs[0], workload_id, 0, tail, timeout)

    log_snapshot = logs

    def _tail(self, ref: NodeRef, workload_id: str, rank: int, tail: int, timeout: float) -> str:
        return self.agent.tail(ref, workload_id, rank, tail, timeout=timeout) or ""

    def stream_logs(
        self,
        workload_id: str,
        *,
        hosts: Sequence[str] | None = None,
        tail: int = 60,
        on_line: Callable[[str], None],
    ) -> LogStream | None:
        """Follow the head rank's log until closed or the rank exits. None
        when no node is known for the workload."""
        refs = self._refs_for(workload_id, hosts)
        if not refs:
            return None
        return self.agent.stream(
            refs[0], f"/agent/workloads/{workload_id}/logs",
            {"rank": 0, "tail": tail, "follow": 1}, on_line,
        )

    def stop(
        self, workload_id: str, *, hosts: Sequence[str] | None = None, grace_s: int = 10
    ) -> tuple[bool, str]:
        """Stop and remove every rank. ``(every node answered, one line per node)``."""
        refs = self._refs_for(workload_id, hosts)
        if not refs:
            return False, f"no node is known for workload {workload_id}"
        answers = self._fan_out(
            refs,
            lambda ref: self.agent.delete(
                ref, f"/agent/workloads/{workload_id}", params={"grace": grace_s},
                timeout=self.stop_timeout_s,
            ),
            within=self.stop_timeout_s,
        )
        ok = True
        lines: list[str] = []
        for ref, outcome in zip(refs, answers):
            if isinstance(outcome, Exception):
                ok = False
                lines.append(_said(ref, outcome))
                continue
            status, payload = outcome
            if status != 200 or not isinstance(payload, dict):
                ok = False
                lines.append(f"{ref.node_id}: refused ({status}: {error_message(payload)})")
                continue
            rows = payload.get("ranks") or []
            if not rows:
                lines.append(f"{ref.node_id}: nothing to stop")
            for row in rows:
                lines.append(
                    f"{ref.node_id}: stopped r{row.get('rank')} (exit {row.get('exit_code')})"
                )
        return ok, "\n".join(lines)

    def post_mortem(
        self, workload_id: str, *, hosts: Sequence[str] | None = None, tail: int = 300
    ) -> dict[int, str]:
        """Every rank's last lines, by rank, each headed by how the rank ended
        (``rank 0 exited with code 137``) when the node knows; then the
        containers are removed. A rank that cannot be read is absent.

        Reading and removing are one step on purpose: the container is kept
        after death only so its exit code and last lines survive to be read
        here (it is not ``--rm``), and once they are, leaving it would be a
        stopped container per failure accumulating on every node.
        """
        refs = self._refs_for(workload_id, hosts)
        if not refs:
            return {}
        items = list(enumerate(refs))
        tails = self._fan_out(
            items,
            lambda item: self._tail(item[1], workload_id, item[0], tail, self.stop_timeout_s),
            within=self.stop_timeout_s,
        )
        exits = self._fan_out(
            items,
            lambda item: self._exit_code(item[1], workload_id, item[0]),
            within=self.stop_timeout_s,
        )
        out: dict[int, str] = {}
        for rank, (text, code) in enumerate(zip(tails, exits)):
            head = f"rank {rank} exited with code {code}" if isinstance(code, int) else ""
            body = text if isinstance(text, str) else ""
            joined = "\n".join(part for part in (head, body) if part)
            if joined:
                out[rank] = joined
        self.stop(workload_id, hosts=hosts, grace_s=0)
        return out

    def _exit_code(self, ref: NodeRef, workload_id: str, rank: int) -> int | None:
        """The exit code the node recorded for *rank*, or None when it has none."""
        status, payload = self.agent.get(
            ref, f"/agent/workloads/{workload_id}", timeout=self.stop_timeout_s
        )
        if status != 200 or not isinstance(payload, dict):
            return None
        for row in payload.get("ranks") or []:
            if isinstance(row, dict) and row.get("rank") == rank:
                code = row.get("exit_code")
                return code if isinstance(code, int) else None
        return None

    def _fan_out(self, items: Sequence[Any], fn: Callable[[Any], Any], *, within: float) -> list[Any]:
        """`agentclient.fan_out` on this launcher's clock, *within* seconds from now."""
        return fan_out(items, fn, deadline=self._clock() + within, clock=self._clock)


def _said(ref: NodeRef, exc: BaseException) -> str:
    """``<node>: <what went wrong>``, without naming the node twice when the
    error already does."""
    return str(exc) if isinstance(exc, AgentError) else f"{ref.node_id}: {exc}"
