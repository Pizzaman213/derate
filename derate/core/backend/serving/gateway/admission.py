"""Admission control: the request-level half of out-of-memory prevention.

The deployment manager watches nodes. The gateway watches requests. Before proxying anything
we estimate what it will cost in KV cache, refuse it if the deployment cannot
afford it, and hold the commitment until the response completes.

A cluster that accepts everything and OOMs an hour in has not solved the
problem this project exists to solve.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from backend.contracts import Deployment, DeploymentState, ModelShape, is_discrete
from backend.models.deploy.events import (
    MEMORY_CRITICAL_FRACTION,
    memory_fraction,
    memory_fractions,
)
from backend.access.limits.service import (
    completions_requested,
    largest_batch_prompt,
    requested_output,
)
from backend.access.limits.service import estimate_prompt_tokens as limits_estimate

from .settings import GatewaySettings

log = logging.getLogger("gateway.admission")

# Bytes per element for KV cache dtypes. Only used by the fallback estimator
# below; the fit calculator's kv_bytes_per_token is preferred whenever it is available.
_KV_ELEMENT_BYTES = {
    "fp32": 4.0,
    "float32": 4.0,
    "bf16": 2.0,
    "bfloat16": 2.0,
    "fp16": 2.0,
    "float16": 2.0,
    "fp8": 1.0,
    "float8": 1.0,
    "fp8_e5m2": 1.0,
    "fp8_e4m3": 1.0,
    "int8": 1.0,
}

BLOCK_MEMORY_CRITICAL = "memory_critical"
BLOCK_DRAINING = "draining"
BLOCK_RATE_LIMITED = "rate_limited"


@dataclass
class AdmissionDecision:
    ok: bool
    status: int = 200
    code: str = ""
    message: str = ""
    retry_after_s: int | None = None
    kv_bytes: int = 0
    prompt_tokens: int = 0
    requested_tokens: int = 0


def kv_bytes_per_token_fallback(shape: ModelShape, kv_dtype: str) -> float:
    """Per-token KV cost of a shape with no `cache_layout` (MLA, or stored
    before layouts existed); `_kv_cost` prices every other from its layers.

    Deliberately ignores sliding-window savings. Over-charging refuses a
    request that would have fit; under-charging OOMs the node.
    """
    elem = _KV_ELEMENT_BYTES.get(kv_dtype.lower(), 2.0)
    if shape.mla_latent_dim:
        # MLA stores one compressed latent per layer, plus the decoupled RoPE
        # component cached alongside it -- never the latent alone. Dropping
        # the RoPE half under-counts a DeepSeek-family cache by about 11
        # percent, in the OOM direction (M-10).
        return (
            shape.num_layers
            * (shape.mla_latent_dim + shape.effective_mla_rope_dim)
            * elem
        )
    return 2.0 * shape.num_layers * shape.num_kv_heads * shape.effective_head_dim * elem


class AdmissionController:
    def _critical_fraction(self, profile) -> float:
        """The memory fraction at which *profile*'s node stops admitting.

        ``critical_memory_pct`` everywhere, as the operator set it. A discrete
        card is planned to 98% (``contracts.DISCRETE_GUARDRAIL``), so at the
        shipped 0.95 every model sized to it would be refused traffic: there,
        and only while the setting is still the shipped default, the line is
        the discrete watch's own (``events.memory_fractions``). An operator who
        chose a value keeps it in both directions.
        """
        configured = self._settings.critical_memory_pct
        if is_discrete(profile) and configured == MEMORY_CRITICAL_FRACTION:
            return memory_fractions(profile)[1]
        return configured

    def __init__(
        self,
        *,
        registry,
        fit,
        deployments,
        settings: GatewaySettings,
        events=None,
    ) -> None:
        self._registry = registry
        self._fit = fit
        self._deployments = deployments
        self._settings = settings
        self._events = events
        # target_id -> set of reasons it is not admitting
        self._blocks: dict[str, set[str]] = {}
        # deployment_id -> outstanding KV commitment in bytes
        self._committed: dict[str, int] = {}
        self._task: asyncio.Task | None = None

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        self.reconcile()
        self._task = asyncio.create_task(self._reconcile_loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _reconcile_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._settings.admission_reconcile_interval_s)
                self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("admission reconcile failed")

    # -- blocking ----------------------------------------------------------

    def is_blocked(self, target_id: str) -> bool:
        return bool(self._blocks.get(target_id))

    def blocks(self, target_id: str) -> set[str]:
        return set(self._blocks.get(target_id, ()))

    def block(self, target_id: str, reason: str) -> None:
        if reason not in self._blocks.setdefault(target_id, set()):
            log.warning("no longer admitting to %s: %s", target_id, reason)
            if self._events is not None:
                self._events.admission_blocked(
                    target_id, sorted(self._blocks[target_id] | {reason})
                )
        self._blocks[target_id].add(reason)

    def unblock(self, target_id: str, reason: str) -> None:
        reasons = self._blocks.get(target_id)
        if not reasons:
            return
        reasons.discard(reason)
        if not reasons:
            self._blocks.pop(target_id, None)
            if self._events is not None:
                self._events.admission_cleared(target_id)
            log.info("admitting to %s again", target_id)

    def set_memory_critical(self, deployment_id: str, critical: bool) -> None:
        """Called by the deployment manager when a deployment's memory goes critical.

        Stops new admissions. Never kills in-flight work: outstanding requests
        run to completion and release their commitments normally.
        """
        if critical:
            self.block(deployment_id, BLOCK_MEMORY_CRITICAL)
        else:
            self.unblock(deployment_id, BLOCK_MEMORY_CRITICAL)

    def set_draining(self, deployment_id: str, draining: bool) -> None:
        if draining:
            self.block(deployment_id, BLOCK_DRAINING)
        else:
            self.unblock(deployment_id, BLOCK_DRAINING)

    def reconcile(self) -> None:
        """Derive memory pressure from the registry's live node telemetry.

        Runs twice a second, which is what makes "stops admitting within one
        second of a critical memory event" true even if nobody calls
        set_memory_critical explicitly.
        """
        try:
            nodes = {n.profile.node_id: n for n in self._registry.list_nodes()}
        except Exception:
            log.exception("registry unavailable during admission reconcile")
            return
        try:
            deployments = self._deployments.list()
        except Exception:
            log.exception("deployment list unavailable during admission reconcile")
            return

        critical_nodes = set()
        for node_id, state in nodes.items():
            limit = state.profile.addressable_memory
            if limit > 0 and memory_fraction(state) >= self._critical_fraction(state.profile):
                critical_nodes.add(node_id)

        for dep in deployments:
            node_ids = list(dep.plan.node_ids) if dep.plan else []
            pressured = any(n in critical_nodes for n in node_ids)
            unhealthy = any(
                node_id in nodes and not nodes[node_id].healthy for node_id in node_ids
            )
            if pressured:
                self.block(dep.deployment_id, BLOCK_MEMORY_CRITICAL)
            else:
                self.unblock(dep.deployment_id, BLOCK_MEMORY_CRITICAL)

            if dep.state in (DeploymentState.STOPPING, DeploymentState.STOPPED):
                self.block(dep.deployment_id, BLOCK_DRAINING)
            elif unhealthy and dep.state is DeploymentState.FAILED:
                self.block(dep.deployment_id, BLOCK_DRAINING)
            else:
                self.unblock(dep.deployment_id, BLOCK_DRAINING)

    # -- cost estimation ---------------------------------------------------

    def kv_bytes_per_token(self, shape: ModelShape, kv_dtype: str) -> float:
        estimator = getattr(self._fit, "kv_bytes_per_token", None)
        if callable(estimator):
            try:
                return float(estimator(shape, kv_dtype))
            except Exception:
                log.exception("fit.kv_bytes_per_token failed, using fallback")
        return kv_bytes_per_token_fallback(shape, kv_dtype)

    def _kv_cost(self, deployment: Deployment, tokens: int, sequences: int) -> int:
        """The pool bytes *tokens* spread over *sequences* take.

        A share of the pool the gate approved, by the gate's own reading of
        what each layer keeps. Counted as a rate per token instead, an idle
        RWKV-7 deployment answered 429 to a request its plan had room for
        sixteen of, and Nemotron 3 Nano admitted 2 of 16.
        """
        shape, slots = deployment.shape, deployment.max_concurrent_seqs
        pool = getattr(getattr(deployment.fit, "breakdown", None), "kv_cache", 0) or 0
        context = deployment.context_length
        if not (shape.cache_layout and deployment.plan and pool and slots and context):
            per_token = self.kv_bytes_per_token(shape, self._settings.default_kv_dtype)
            return int(per_token * tokens / self.kv_divisor(deployment))
        from backend.models.fit.engine_room import shared_chunk
        from backend.models.fit.kv import effective_kv_dtype, share_of_slot

        dtype = effective_kv_dtype(
            deployment.kv_dtype or self._settings.default_kv_dtype, shape, deployment.runtime)
        # The step the pool was sized with: 8,192 tokens on a 96 GiB card, where
        # the small one charged each short request two slots' worth.
        states = [self._registry.get_node(n) for n in deployment.plan.node_ids] if self._registry else []
        chunk = shared_chunk([s.profile for s in states if s], deployment.runtime,
                             deployment.engine_options.max_num_batched_tokens)
        share = share_of_slot(shape, deployment.plan, dtype, context, tokens / sequences, chunk)
        return int(pool / slots * share) * sequences

    def estimate_prompt_tokens(self, body: dict) -> int:
        """`limits.service.estimate_prompt_tokens` at this gateway's settings:
        one formula, so the KV commitment, the prompt cap and the figure a
        request settles at when no usage arrives cannot disagree."""
        return limits_estimate(
            body,
            chars_per_token=self._settings.chars_per_token,
            per_message=self._settings.tokens_per_message_overhead,
        )

    @staticmethod
    def explicit_max_tokens(body: dict) -> int | None:
        """The largest explicit output ceiling per completion, or None --
        every spelling the engines read, ``n_predict`` included. ``-1`` is
        "no ceiling" and reads as None. ``ValueError`` for any other value that
        is not a positive integer: the engine coerces ``"100000"``."""
        asked = requested_output(body)
        return int(asked[1]) if asked is not None else None

    def kv_budget(self, deployment: Deployment) -> int:
        breakdown = getattr(deployment.fit, "breakdown", None)
        kv = getattr(breakdown, "kv_cache", 0) if breakdown else 0
        return int(kv * self._settings.kv_budget_fraction)

    @staticmethod
    def kv_divisor(deployment: Deployment) -> int:
        plan = deployment.plan
        if plan is None:
            return 1
        # KV is sharded across tensor-parallel ranks and split by layer across
        # pipeline stages, so the per-node share is divided by both.
        return max(1, plan.tensor_parallel * plan.pipeline_parallel)

    def committed(self, deployment_id: str) -> int:
        return self._committed.get(deployment_id, 0)

    # -- the gate ----------------------------------------------------------

    def check(self, deployment: Deployment, body: dict) -> AdmissionDecision:
        prompt_tokens = self.estimate_prompt_tokens(body)
        try:
            explicit_max = self.explicit_max_tokens(body)
            # n / best_of / a prompt batch: each copy generates its own tokens.
            copies = completions_requested(body)
        except ValueError as exc:
            return AdmissionDecision(
                ok=False, status=400, code="invalid_request", message=str(exc),
            )
        physical = deployment.shape.qwen4_cache is not None
        if physical:
            from backend.models.fit.qwen4_cache import qwen4_allocation, require_qwen4_launch

            try:
                require_qwen4_launch(
                    deployment.shape, deployment.plan, deployment.runtime, deployment.image_id,
                    deployment.kv_dtype, deployment.engine_options, deployment.speculative,
                    deployment.speculative_tokens, deployment.extra_args, deployment.custom_command,
                )
                allocation = qwen4_allocation(
                    deployment.shape, deployment.plan, deployment.context_length,
                    deployment.max_concurrent_seqs, deployment.kv_dtype,
                )
                approved = deployment.fit.breakdown.kv_cache
                if not isinstance(approved, int) or isinstance(approved, bool):
                    raise ValueError("stored physical cache reservation does not match the configured slots")
                # vLLM is handed exactly this reservation
                # (`--kv-cache-memory-bytes`), so the two must be equal. SGLang
                # has no such flag -- its pool is `--mem-fraction-static` of what
                # is free -- and a DFlash draft's cache rides on the gate's
                # figure, so it only has to COVER the target's slots.
                matches = (
                    approved >= allocation.total_bytes if deployment.runtime == "sglang"
                    else approved == allocation.total_bytes
                )
                if not matches:
                    raise ValueError("stored physical cache reservation does not match the configured slots")
            except (ValueError, TypeError, AttributeError) as exc:
                return AdmissionDecision(
                    ok=False, status=503, code="physical_cache_unverified", message=str(exc),
                )
        context_limit = deployment.context_length
        # A /v1/completions batch is one sequence per prompt, and the engine
        # checks the context per prompt: the context test reads the longest
        # member, never the batch's sum, which refused every lm-eval-style
        # scoring batch whose members each fit.
        longest = largest_batch_prompt(body)
        sequence_tokens = (
            prompt_tokens if longest is None
            else self.estimate_prompt_tokens({**body, "prompt": longest})
        )

        # 400: a single request that cannot fit the context, whatever the load.
        # Only explicit numbers are used here so a client is never refused over
        # a generation length it did not ask for.
        hard_tokens = sequence_tokens + (explicit_max or 0)
        if context_limit and hard_tokens > context_limit:
            return AdmissionDecision(
                ok=False,
                status=400,
                code="context_length_exceeded",
                message=(
                    f"Request needs about {hard_tokens} tokens "
                    f"({sequence_tokens} prompt + {explicit_max or 0} completion) "
                    f"but deployment '{deployment.served_name}' is configured for "
                    f"a context length of {context_limit}."
                ),
                prompt_tokens=prompt_tokens,
                requested_tokens=hard_tokens,
            )

        # The engine runs at most max_concurrent_seqs sequences at once, so
        # n / best_of / batch copies past that never hold cache together.
        # Charging every copy asked an idle deployment for more than its whole
        # budget and answered 429 for ever, however often the client retried.
        per_copy = explicit_max or self._settings.assumed_max_tokens
        live = copies
        if deployment.max_concurrent_seqs > 0:
            live = min(copies, deployment.max_concurrent_seqs)
        requested = prompt_tokens + per_copy * live
        if longest is not None:
            # A batch's members are separate sequences too: no more than
            # `live` of them, each at most the longest, are resident at once.
            requested = min(requested, (sequence_tokens + per_copy) * live)
        kv_cost = self._kv_cost(deployment, requested, max(1, live))

        budget = self.kv_budget(deployment)
        if physical:
            kv_cost = min(copies, deployment.max_concurrent_seqs) * allocation.sequence_bytes
            budget = max(0, self.kv_budget(deployment) - allocation.shared_bytes)
        used = self.committed(deployment.deployment_id)
        if (physical or budget > 0) and used + kv_cost > budget:
            return AdmissionDecision(
                ok=False,
                status=429,
                code="kv_cache_exhausted",
                message=(
                    f"Deployment '{deployment.served_name}' has "
                    f"{max(0, budget - used) / 1024**2:.0f} MiB of KV cache free "
                    f"but this request needs about {kv_cost / 1024**2:.0f} MiB. "
                    "Retry when in-flight requests complete."
                ),
                retry_after_s=self._settings.retry_after_default_s,
                kv_bytes=kv_cost,
                prompt_tokens=prompt_tokens,
                requested_tokens=requested,
            )

        return AdmissionDecision(
            ok=True,
            kv_bytes=kv_cost,
            prompt_tokens=prompt_tokens,
            requested_tokens=requested,
        )

    def commit(self, deployment_id: str, kv_bytes: int) -> None:
        self._committed[deployment_id] = self.committed(deployment_id) + kv_bytes

    def release(self, deployment_id: str, kv_bytes: int) -> None:
        remaining = self.committed(deployment_id) - kv_bytes
        if remaining > 0:
            self._committed[deployment_id] = remaining
        else:
            self._committed.pop(deployment_id, None)
