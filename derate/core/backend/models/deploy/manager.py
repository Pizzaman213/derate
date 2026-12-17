"""The deployment manager.

Turns an approved plan into a running backend, tracks it, and tears it down.
Owns the lifecycle FSM, the health and memory watch, and reconciliation
across a control-plane restart.

Four rules this file exists to enforce:

* The fit calculator's verdict gates every launch. WONT_FIT never produces a
  launch attempt, and the refusal carries its reason unedited -- it is more
  specific than anything written here.
* One node runs one copy of a model. A node here is one GPU, so a second copy
  of the same model on it is not a second machine's worth of throughput: it is
  the same weights loaded twice out of one pool of unified memory that the fit
  gate budgeted for one of them.
* Illegal transitions raise. A manager that silently corrects one ships a
  deployment record that lies about what is running.
* Memory pressure sheds load, it never kills. Shedding is recoverable;
  killing a loaded 120B model is twenty minutes of reload.
"""

from __future__ import annotations

import logging
import os
import re
import dataclasses
import secrets
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterable

from backend.models.bench import measurements
from backend.contracts.deployment import (
    EngineOptions,
    Lifecycle,
    check_speculative_tokens,
)
from backend.contracts import (
    FRAMEWORK_OVERHEAD,
    Deployment,
    DeploymentOrigin,
    DeploymentState as S,
    FitResult,
    Modality,
    ModelShape,
    NodeState,
    ParallelismPlan,
    RegistryPort,
    SpeculativeSpec,
    Verdict,
    guardrail_for,
    is_discrete,
)
from backend.core.sigprobe import accepts_kwarg
from backend.core.procmatch import matches_deployment

from . import events as ev
from backend.cluster import alerts
from .events import EventBus
from .fsm import SERVING, TERMINAL, check as fsm_check
from .health import HEALTH_PATHS, probe, wrong_model
from .progress import (
    BACKEND_LOG_MARK,
    LAUNCHER_OUTPUT_MARK,
    MAX_LINE_CHARS,
    LaunchProgress,
    advance as advance_progress,
    clean_lines,
    collapse_frames,
    explain_failure,
    frame_slot,
    from_runtime_log,
    not_in_launcher_dump,
)
from backend.models.Drate_infrince.engines import spec_for
from backend.models.Drate_infrince.engines.sglang import outside_pool as sglang_outside_pool
from backend.models.Drate_infrince.flags import (
    graph_capture_refusal,
    kv_cache_dtype_refusal,
    llamacpp_model_refusal,
    own_flags_refusal,
    quantization_refusal,
    engine_options_refusal,
    engine_options_set_fields,
    nccl_env_refusal,
    parse_nccl_env,
    speculative_refusal,
)
from backend.models.Drate_infrince.engines.vllm.gguf import gguf_refusal
from backend.models.Drate_infrince.command import check_extra_args_safe, check_identifiers
from backend.models.Drate_infrince.launcher import (
    LaunchError,
    Launcher,
    default_served_name,
    is_oom,
)
from .legacy import sparkrun_cutover_error
from .utilization import DISCRETE_FREE_HEADROOM, FREE_HEADROOM, MIN_UTILIZATION, utilization_for
from .store import TERMINAL_RECORDS_KEPT, DeploymentStore, safe_deployment_id

from backend.core.paths import data_dir

from backend.core.redaction import REDACTED

_SHA = re.compile(r"[0-9a-f]{40}")


def _scrub_key(record: "_Record", text: str) -> str:
    """The record's runtime API key, replaced wherever the launcher or the
    runtime prints it, before the text is kept, shown or archived."""
    key = (getattr(record, "handle", None) or {}).get("runtime_api_key")
    return text.replace(key, REDACTED) if key and text else text


def _key_kw(record: "_Record") -> dict[str, str]:
    """The probe's `api_key` kwarg, only when this deployment has a key: a
    pre-key engine answers `/v1/models` without one."""
    key = (getattr(record, "handle", None) or {}).get("runtime_api_key")
    return {"api_key": key} if key else {}

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 5.0
#: Two consecutive misses at a 5s poll puts a dead backend in FAILED inside
#: 15 seconds, which is the acceptance bar.
HEALTH_FAIL_THRESHOLD = 2
READY_TIMEOUT_S = 1800.0
READY_POLL_INTERVAL_S = 3.0
#: How many readiness polls between liveness checks of the container. One: the
#: check is a dictionary read on the node agent (its workload table is fed by
#: `docker events`), so it costs nothing to ask on every pass, and a container
#: that dies during load is noticed within one poll rather than five.
READY_LIVENESS_EVERY = 1
#: Lines of existing log to take before following. Everything after this
#: arrives as it is printed, so this number only has to cover the gap between
#: the container starting and the subscription -- but the gap is where a
#: launch that failed early already said why.
#:
#: It was 60, which was wrong for exactly that reason: a real failed launch on
#: this box ended `RuntimeError: Engine core initialization failed. See root
#: cause above.`, and the root cause above it was a `ValueError` about GPU
#: memory some 40 lines further back, past the tail. A traceback that tells
#: you to look above is worthless if the buffer starts below it. This is one
#: transfer per launch, not a poll -- the cost of the larger window is paid
#: once.
LOG_TAIL_LINES = 300
#: How long to wait before starting the follower again after it dies. The
#: node agent's follower may not be attached the instant the container starts.
LOG_STREAM_RETRY_S = 6.0
#: How many times. A runtime whose log cannot be followed at all is a caption
#: this launch does without, not a subprocess started every few seconds for
#: half an hour.
LOG_STREAM_ATTEMPTS = 5
#: How long the post-mortem waits for a log tail it is only going to read
#: once. See _post_mortem: the call follows, so this is when to stop listening
#: rather than how long the answer takes to arrive.
POST_MORTEM_READ_S = 10.0
#: Lines of launcher output and backend log kept per deployment, for the sheet
#: that shows them. Enough to hold a whole vLLM startup -- the log that matters
#: is the one from the launch that is going wrong -- and small enough that a
#: fleet of them is not a memory decision anybody has to think about.
LOG_BUFFER_LINES = 500
#: Where a failed launch's log is written, under ``state_dir`` beside the
#: deployment records, because it is evidence about a deployment rather than
#: something this process said about itself.
#:
#: The buffer above is per deployment and a retry is a NEW deployment with its
#: own, so a relaunch does not overwrite it -- what loses it is this process
#: restarting. Between the two, the reason a launch failed survived only as
#: long as the coordinator did.
#:
#: Which mattered on the first real launch from a containerized node: three
#: attempts, the first two `RuntimeError: Engine core initialization failed.
#: See root cause above.` -- and the root cause above, `ValueError: No
#: available memory for the cache blocks`, was in a buffer nobody had a reason
#: to open and a file the next attempt had already overwritten.
#: How often a launch waiting for a node to finish starting something else
#: re-checks. Short: the thing it is waiting for takes minutes, and the cost of
#: asking is a set lookup.
STARTING_GATE_POLL_S = 0.5
FAILED_LOG_DIR = "failed-launches"
#: How many of them to keep. A box that fails a lot is exactly the box you
#: want the last few from, and 500 lines each is not a disk decision.
FAILED_LOGS_KEPT = 50
STOP_CONFIRM_TIMEOUT_S = 30.0
#: Per-request budget when talking to a node agent during a forced stop.
#: Long enough to cover the agent's own SIGTERM grace plus SIGKILL wait.
AGENT_KILL_TIMEOUT_S = 25.0

#: M-15: the acceptance bar above assumed an instant probe. health.probe()
#: tries up to len(HEALTH_PATHS) URLs, each able to block for its own
#: timeout -- a HANGING (not merely refused) health endpoint can blow the bar
#: even though the threshold*poll_interval arithmetic still looks fine on
#: paper. We derive the per-path probe timeout every tick from the poll
#: cycle: with n = health_fail_threshold misses needed, the watch loop's own
#: wait contributes n*poll_interval_s before the bound is reached, which
#: leaves (DEATH_BOUND_S - n*poll_interval_s) of probing time per miss;
#: dividing that by the URLs probe() tries per deployment yields a per-path
#: timeout, and PROBE_OVERHEAD_S is shaved off first so the non-probe work
#: tick() does every pass (a registry list, a store save per settled record)
#: has room too -- the bound is meant to be an upper bound, not a value the
#: arithmetic lands on exactly with no slack.
#:
#: watched_count does NOT divide this budget. It used to: an earlier version
#: divided the per-tick probe budget by the number of SERVING deployments,
#: on the theory that tick() probes them one at a time so their timeouts sum.
#: MIN_PROBE_TIMEOUT_S then floored that per-deployment share, which meant
#: past watched_count = budget_per_tick / MIN_PROBE_TIMEOUT_S (6 deployments
#: at the shipped constants) the floor won and the *sum* over all deployments
#: grew without bound -- 16s at 6 watched deployments, 30s at 20, worse than
#: the ~22s this fix was meant to close. tick() instead probes every
#: deployment's backend concurrently (see _probe_backends) so watched_count
#: no longer lengthens a tick at all: the whole probing phase costs about
#: one deployment's worth of probing, however many are watched, up to
#: MAX_PROBE_WORKERS.
#:
#: One honest limit even with that fix: a probe's *timeout* argument bounds
#: each individual socket operation (connect, one recv), not the call's
#: total wall time -- a "slow drip" responder that sends a trickle of bytes
#: just inside the timeout window, or a blocking DNS lookup, can in
#: principle keep resetting it forever. _probe_backends puts a hard deadline
#: on *joining* each probe thread for exactly this reason: that stops the
#: tick from waiting past the intended budget, though the thread itself is
#: only reaped once its underlying socket call eventually does return --
#: it is a daemon thread so a still-stuck one cannot block process exit.
DEATH_BOUND_S = 15.0
#: Never so small a real, merely-slow-but-alive backend starts flapping.
MIN_PROBE_TIMEOUT_S = 0.25
#: Headroom subtracted from the per-tick probe budget for the non-probe work
#: tick() does every pass -- see DEATH_BOUND_S above.
PROBE_OVERHEAD_S = 0.3
#: Caps the thread pool _probe_backends spins up per tick. Past this many
#: concurrently-watched deployments, probing partially serializes again and
#: DEATH_BOUND_S is no longer provable by construction -- an accepted,
#: documented limit rather than an unbounded thread pool, since a single
#: control plane watching this many deployments at once is already far
#: outside today's expected scale.
MAX_PROBE_WORKERS = 64


class LaunchRefused(RuntimeError):
    """The fit gate said no.

    ``str(exc)`` and ``exc.reason`` are the fit calculator's reason, character
    for character. Do not paraphrase it on the way to the user.
    """

    def __init__(self, fit: FitResult) -> None:
        super().__init__(fit.reason)
        self.reason = fit.reason
        self.fit = fit
        self.verdict = fit.verdict




class DuplicateDeployment(RuntimeError):
    """A node in this plan is already running this model, or the cluster is
    already serving this name.

    ``clash`` says which rule was hit -- ``"model"`` or ``"served_name"`` --
    and ``str(exc)`` says it in the sentence, because this refusal renders
    verbatim like every other one here. Both name the deployment in the way
    and what to do about it: a refusal that does not is a dead end.
    """

    def __init__(self, existing: Deployment, *, clash: str = "served_name") -> None:
        nodes = ", ".join(existing.plan.node_ids)
        where = "%s as %s (%s)" % (nodes, existing.deployment_id, existing.state.value)
        if clash == "model":
            message = (
                "%s is already deployed on %s. A node runs one copy of a "
                "model: a second copy shares that node's GPU and its unified "
                "memory with the first, which the fit gate budgeted for one "
                "deployment. Stop %s, or place this launch on nodes that are "
                "not already running it."
                % (existing.shape.model_id, where, existing.deployment_id)
            )
        else:
            message = (
                "%s is already deployed on %s. A served name is one "
                "deployment across the whole cluster: it is what clients pass "
                "as the model, what the gateway routes on, and what the floor "
                "captions a band with, so a second one answering to it leaves "
                "two deployments to stop and no way to tell which one served "
                "a reply. Stop %s, or serve this one under a different name -- "
                "a second replica is a different name, not the same one twice."
                % (existing.served_name, where, existing.deployment_id)
            )
        super().__init__(message)
        self.existing = existing
        self.clash = clash


@dataclass
class _Record:
    """A deployment plus everything the watch loop needs to track it."""

    deployment: Deployment
    handle: dict[str, Any] = field(default_factory=dict)
    health_failures: int = 0
    node_severity: dict[str, str] = field(default_factory=dict)  # node_id -> ok|warning|critical
    unhealthy_nodes: set[str] = field(default_factory=set)
    #: What this launch is doing right now, when it is still launching.
    #:
    #: In memory and nowhere else. `Deployment` is a frozen contract
    #: (00-architecture.md section 4.6) and this is neither a fact about the
    #: deployment nor worth surviving a restart: after one, the phase is
    #: whatever the backend's log says next, which is more current than
    #: anything that could have been persisted.
    progress: LaunchProgress | None = None
    #: The launcher's output and the backend's log, in the order they arrived,
    #: kept so a person can read what a launch actually did.
    #:
    #: Free: these are the same lines the progress classifier is already being
    #: handed. Bounded, because a startup log is not a durable record and this
    #: one lives in the coordinator's memory.
    log_lines: deque[str] = field(default_factory=lambda: deque(maxlen=LOG_BUFFER_LINES))
    #: Set by `stop()` BEFORE the launcher is asked to tear a LAUNCHING record
    #: down. The ready-waiter reads the SIGTERM traceback as a fatal marker
    #: and the liveness read sees the exit; with this set, `_fail_launch`
    #: records the operator's request rather than a crash, so the restart
    #: policy (which keys on the reason) leaves it alone.
    stop_requested: bool = False

    @property
    def workload_id(self) -> str | None:
        return self.handle.get("workload_id")

    @property
    def hosts(self) -> list[str]:
        return list(self.handle.get("hosts") or [])

    def degraded_reasons(self) -> list[str]:
        reasons = [
            "node %s memory %s" % (node_id, sev)
            for node_id, sev in sorted(self.node_severity.items())
            if sev in ("warning", "critical")
        ]
        reasons += ["node %s unhealthy" % n for n in sorted(self.unhealthy_nodes)]
        return reasons

    def admitting(self) -> bool:
        """False once any node crosses critical. The gateway reads this."""
        return "critical" not in self.node_severity.values()


class DeploymentManager:
    """DeploymentPort over the Drate_infrince launcher."""

    def __init__(
        self,
        adapter: Launcher | None = None,
        registry: RegistryPort | None = None,
        *,
        state_dir: Path | str | None = None,
        bus: EventBus | None = None,
        poll_interval_s: float = POLL_INTERVAL_S,
        health_fail_threshold: int = HEALTH_FAIL_THRESHOLD,
        ready_timeout_s: float = READY_TIMEOUT_S,
        ready_poll_interval_s: float = READY_POLL_INTERVAL_S,
        stop_confirm_timeout_s: float = STOP_CONFIRM_TIMEOUT_S,
        clock: Callable[[], float] = time.time,
        id_factory: Callable[[], str] | None = None,
        probe_fn: Callable[..., tuple[bool, str | None]] = probe,
        autostart: bool = True,
    ) -> None:
        state_dir = Path(state_dir) if state_dir is not None else data_dir()
        self.adapter = adapter or Launcher(registry)
        self.registry = registry
        self.store = DeploymentStore(state_dir / "deployments")
        self.failed_log_dir = state_dir / FAILED_LOG_DIR
        #: Nodes with an engine between `docker run` and ready. See
        #: _hold_starting: two vLLM startups on one node bill each other's
        #: allocations to their own memory budget, so they are serialised.
        self._starting: set[str] = set()
        self._starting_cv = threading.Condition()
        self.bus = bus or EventBus()
        self.poll_interval_s = poll_interval_s
        self.health_fail_threshold = health_fail_threshold
        self.ready_timeout_s = ready_timeout_s
        self.ready_poll_interval_s = ready_poll_interval_s
        self.stop_confirm_timeout_s = stop_confirm_timeout_s
        self._clock = clock
        # Rotation cursor for _probe_backends when the fleet exceeds
        # MAX_PROBE_WORKERS: which window of SERVING deployments gets probed
        # this tick. Watch-thread only; no lock needed.
        self._probe_offset = 0
        self._id_factory = id_factory or (lambda: "d-%s" % uuid.uuid4().hex[:8])
        self._probe = probe_fn
        # `health_path` is an additive deviation from the pre-existing
        # `probe_fn` signature, so it is offered through the signature probe
        # (`backend/core/sigprobe.py`): checked once here rather than at every call, since
        # `probe_fn` is fixed for the manager's lifetime, so a test double
        # that predates this kwarg keeps working unchanged instead of raising
        # a TypeError the first time a launch reaches it.
        self._probe_accepts_health_path = accepts_kwarg(probe_fn, "health_path")
        # Same rule for the runtime key (H3): a probe double that predates it
        # is probed without one rather than raising TypeError on every call.
        self._probe_accepts_api_key = accepts_kwarg(probe_fn, "api_key")

        self._lock = threading.RLock()
        self._records: dict[str, _Record] = {}
        self._stop_event = threading.Event()
        self._watch_thread: threading.Thread | None = None
        self._workers: list[threading.Thread] = []
        self._autostart = autostart

    # -- DeploymentPort ---------------------------------------------------

    def launch(
        self,
        shape: ModelShape,
        plan: ParallelismPlan,
        fit: FitResult,
        runtime: str,
        ctx: int,
        max_seqs: int,
        *,
        served_name: str | None = None,
        modality: Modality = Modality.TEXT,
        extra_args: tuple[str, ...] = (),
        custom_command: tuple[str, ...] = (),
        speculative: SpeculativeSpec | None = None,
        enforce_eager: bool = False,
        cudagraph_capture_sizes: tuple[int, ...] | None = None,
        kv_dtype: str | None = None,
        quantization: str | None = None,
        revision: str | None = None,
        speculative_tokens: int = 0,
        trust_remote_code: bool = False,
        engine_options: EngineOptions = EngineOptions(),
        original_window: int | None = None,
        lifecycle: Lifecycle = Lifecycle(),
    ) -> Deployment:
        """Refuse, render, run, then watch for readiness.

        Returns as soon as the deployment is LAUNCHING. A 120B model takes
        minutes to load; blocking the caller for that is not an option, so
        readiness is settled on a worker thread and announced as a
        state_changed event.
        """
        if fit.verdict is Verdict.WONT_FIT:
            # Nothing is started. Not a container, not a record.
            self.bus.emit(
                ev.LAUNCH_REFUSED,
                served_name=served_name or default_served_name(shape),
                model_id=shape.model_id,
                verdict=fit.verdict.value,
                reason=fit.reason,  # the fit calculator's words, verbatim
                limiting_term=fit.limiting_term,
                max_context_that_fits=fit.max_context_that_fits,
                node_ids=list(plan.node_ids),
            )
            raise LaunchRefused(fit)

        name = served_name or default_served_name(shape)
        self._refuse(
            shape,
            plan,
            runtime,
            max_seqs=max_seqs,
            name=name,
            extra_args=extra_args,
            custom_command=custom_command,
            speculative=speculative,
            enforce_eager=enforce_eager,
            cudagraph_capture_sizes=cudagraph_capture_sizes,
            kv_dtype=kv_dtype,
            quantization=quantization,
            speculative_tokens=speculative_tokens,
            engine_options=engine_options,
        )

        with self._lock:
            conflict = self._find_conflict(name, shape.model_id, plan.node_ids)
            if conflict is not None:
                existing, clash = conflict
                raise DuplicateDeployment(existing, clash=clash)

            deployment = Deployment(
                deployment_id=self._id_factory(),
                served_name=name,
                shape=shape,
                plan=plan,
                fit=fit,
                runtime=runtime,
                state=S.PLANNED,
                backend_url=None,
                context_length=ctx,
                max_concurrent_seqs=max_seqs,
                started_at=None,
                last_error=None,
                modality=modality,
                extra_args=tuple(extra_args),
                custom_command=tuple(custom_command),
                speculative=speculative,
                enforce_eager=enforce_eager,
                cudagraph_capture_sizes=(
                    tuple(cudagraph_capture_sizes) if cudagraph_capture_sizes else None
                ),
                kv_dtype=kv_dtype or None,
                quantization=quantization or None,
                # Only a commit sha is a pin; "main", "local", "inline" are not.
                revision=revision if revision and _SHA.fullmatch(revision) else None,
                speculative_tokens=speculative_tokens,
                trust_remote_code=bool(trust_remote_code),
                # The reference this launch will run (env override included);
                # its local id is filled in once the launch has pulled it.
                image=self.adapter.image_for(runtime, plan.node_ids),
                engine_options=engine_options,
                lifecycle=lifecycle,
                original_window=original_window,
            )
            port = self._allocate_port()
            # H3: the engine listens on 0.0.0.0 on the host network; this key
            # is the only thing that lets a caller in, and the gateway is the
            # only holder. Kept in the persisted handle -- never on the
            # Deployment contract, so no serializer can reach it.
            record = _Record(
                deployment=deployment,
                handle={"port": port, "runtime_api_key": secrets.token_hex(32)},
            )
            self._records[deployment.deployment_id] = record
            self._transition(record, S.LAUNCHING)

        worker = threading.Thread(
            target=self._launch_worker,
            args=(record, port),
            name="derate-launch-%s" % deployment.deployment_id,
            daemon=True,
        )
        self._workers.append(worker)
        worker.start()
        self.start()
        return deployment

    def _refuse(
        self,
        shape: ModelShape,
        plan: ParallelismPlan,
        runtime: str,
        *,
        name: str,
        extra_args: tuple[str, ...] = (),
        custom_command: tuple[str, ...] = (),
        speculative: SpeculativeSpec | None = None,
        enforce_eager: bool = False,
        cudagraph_capture_sizes: tuple[int, ...] | None = None,
        kv_dtype: str | None = None,
        quantization: str | None = None,
        speculative_tokens: int = 0,
        engine_options: EngineOptions = EngineOptions(),
        max_seqs: int | None = None,
    ) -> None:
        """Every synchronous launch refusal, raised as ValueError before any
        record exists. Shared by `launch` and the command preview so both
        refuse the same requests with the same words."""
        # M-22: run the same model_id/served_name safety check the renderer
        # runs, but here -- synchronously, before any record or launch
        # worker thread exists. Without this, a hostile (or merely
        # malformed) model_id or served_name still produced a LAUNCHING
        # deployment: the launch worker only discovers the ValueError when
        # the launcher renders on its own thread, several steps later, and
        # reports it as an ordinary launch failure rather than refusing the
        # request up front the way the WONT_FIT check above does.
        check_identifiers(shape.model_id, name)
        # Same reasoning, for the caller's own extra CLI tokens: refuse before
        # any record exists rather than discovering an unsafe token only when
        # the launcher renders on its own thread.
        check_extra_args_safe(extra_args)
        check_extra_args_safe(custom_command, field="custom_command")
        if (refusal := own_flags_refusal(runtime, extra_args, custom_command)) is not None:
            raise ValueError(refusal)
        if extra_args and custom_command:
            raise ValueError(
                "extra_args and custom_command are mutually exclusive: extra_args "
                "appends to the generated serve command, custom_command replaces "
                "it, and a request cannot mean both at once"
            )
        # Same rule, one step further on: a custom command replaces every
        # plan-derived flag, so appending --speculative-config to it would be
        # the one thing that survived the replacement. Refused rather than
        # silently dropped, because the fit gate has already charged the
        # draft's memory against this launch and a caller who saw that charge
        # is entitled to assume the flag went with it.
        if speculative is not None and custom_command:
            raise ValueError(
                "speculative decoding and custom_command are mutually exclusive: "
                "a custom command replaces the plan-derived flags, so the "
                "--speculative-config the fit gate budgeted for would not be "
                "among them. Put the flag in the custom command itself, or drop "
                "the custom command."
            )
        if speculative is not None:
            refusal = speculative_refusal(
                runtime, speculative.method.value, qwen4=shape.qwen4_cache is not None)
            if refusal is not None:
                raise ValueError(refusal)
        if enforce_eager and cudagraph_capture_sizes:
            raise ValueError(
                "enforce_eager and cudagraph_capture_sizes are mutually "
                "exclusive: enforce_eager disables CUDA graph capture "
                "entirely, leaving nothing for a trimmed capture list to "
                "apply to"
            )
        # Same rule as speculative above, for the same reason: a custom
        # command replaces every plan-derived flag, so either lever would be
        # the one thing that silently did not survive the replacement.
        if (enforce_eager or cudagraph_capture_sizes) and custom_command:
            raise ValueError(
                "enforce_eager/cudagraph_capture_sizes and custom_command are "
                "mutually exclusive: a custom command replaces the "
                "plan-derived flags, so neither would be among them. Put the "
                "flag in the custom command itself, or drop the custom "
                "command."
            )
        refusal = graph_capture_refusal(runtime, enforce_eager, cudagraph_capture_sizes)
        if refusal is not None:
            raise ValueError(refusal)
        # Refused rather than dropped, and this one matters more than the two
        # above: the caller has ALREADY been given a fit verdict computed at
        # this width. Silently not passing it is the one failure mode the
        # operator cannot see -- the launch succeeds, honours the halved byte
        # budget, and serves half the context the gate approved.
        refusal = kv_cache_dtype_refusal(
            runtime, kv_dtype, qwen4=shape.qwen4_cache is not None)
        if refusal is not None:
            raise ValueError(refusal)
        # The same rule one term heavier. `kv_dtype` decides how wide a CACHE
        # entry is; this decides how wide a WEIGHT is, and `BYTES_PER_PARAM`
        # differs by 3.5x between bf16 and nvfp4 -- so a dropped flag here
        # budgets a checkpoint the engine is not going to load.
        refusal = quantization_refusal(runtime, quantization)
        if refusal is not None:
            raise ValueError(refusal)
        # A fifth of the same kind, and the only one about the MODEL rather
        # than a flag. A local .gguf path resolves here and names nothing on
        # the node the container starts on, which is the whole point of a CPU
        # runtime: that node is somewhere else.
        refusal = llamacpp_model_refusal(runtime, shape.model_id)
        if refusal is not None:
            raise ValueError(refusal)
        if quantization and custom_command:
            raise ValueError(
                "quantization and custom_command are mutually exclusive: a "
                "custom command replaces the plan-derived flags, so "
                "--quantization would not be among them -- and the fit gate "
                "has already priced this deployment's weights at that scheme. "
                "Put the flag in the custom command itself, or drop the "
                "custom command."
            )
        # Checked at the door, like the three above. NCCL reads its
        # environment once at communicator init and ignores an unknown name
        # without warning, so a misspelling would launch, report as tuned, and
        # run the defaults -- the same silent-drop failure the kv_dtype
        # refusal exists for.
        world = max(1, plan.tensor_parallel * plan.pipeline_parallel * plan.data_parallel)
        refusal = gguf_refusal(runtime, shape, world)
        if refusal is not None:
            raise ValueError(refusal)
        nccl_env = self._nccl_env_for(plan, name, dict(engine_options.env))
        refusal = nccl_env_refusal(runtime, nccl_env, world_size=world)
        if refusal is not None:
            raise ValueError(refusal)
        # Typed engine options: refused, never dropped, for kv_dtype's reason.
        if custom_command and engine_options_set_fields(engine_options):
            raise ValueError(
                "engine options and a custom command can't be combined: the "
                "custom command replaces every derived flag."
            )
        refusal = engine_options_refusal(
            engine_options, runtime, world_size=world, model_id=shape.model_id, sessions=max_seqs)
        if refusal is not None:
            raise ValueError(refusal)
        if kv_dtype and custom_command:
            raise ValueError(
                "kv_dtype and custom_command are mutually exclusive: a custom "
                "command replaces the plan-derived flags, so --kv-cache-dtype "
                "would not be among them -- and the fit gate has already "
                "sized this deployment's cache at that width. Put the flag in "
                "the custom command itself, or drop the custom command."
            )
        check_speculative_tokens(speculative_tokens)
        if speculative_tokens > 0 and speculative is not None:
            raise ValueError(
                "speculative_tokens and speculative are two spellings of one "
                "request; send speculative={method: 'mtp', ...}, the general form."
            )
        if speculative_tokens > 0 and runtime != "vllm":
            raise ValueError(
                "speculative decoding is only supported on the vllm runtime here."
            )

    def preview_launch(
        self,
        shape: ModelShape,
        plan: ParallelismPlan,
        fit: FitResult,
        runtime: str,
        ctx: int,
        max_seqs: int,
        *,
        served_name: str | None = None,
        modality: Modality = Modality.TEXT,
        extra_args: tuple[str, ...] = (),
        custom_command: tuple[str, ...] = (),
        speculative: SpeculativeSpec | None = None,
        enforce_eager: bool = False,
        cudagraph_capture_sizes: tuple[int, ...] | None = None,
        kv_dtype: str | None = None,
        quantization: str | None = None,
        revision: str | None = None,
        speculative_tokens: int = 0,
        trust_remote_code: bool = False,
        engine_options: EngineOptions = EngineOptions(),
        original_window: int | None = None,
    ) -> dict:
        """What `launch` would run, rendered and refused exactly as it would
        be, with nothing started and nothing stored.

        The port and the per-deployment API key are the only parts that
        differ: both are chosen at launch, so the preview names a fixed port
        and omits the key, and says so in `notes`.
        """
        name = served_name or default_served_name(shape)
        self._refuse(
            shape,
            plan,
            runtime,
            max_seqs=max_seqs,
            name=name,
            extra_args=extra_args,
            custom_command=custom_command,
            speculative=speculative,
            enforce_eager=enforce_eager,
            cudagraph_capture_sizes=cudagraph_capture_sizes,
            kv_dtype=kv_dtype,
            quantization=quantization,
            speculative_tokens=speculative_tokens,
            engine_options=engine_options,
        )
        deployment = Deployment(
            deployment_id="preview",
            served_name=name,
            shape=shape,
            plan=plan,
            fit=fit,
            runtime=runtime,
            state=S.PLANNED,
            backend_url=None,
            context_length=ctx,
            max_concurrent_seqs=max_seqs,
            started_at=None,
            last_error=None,
            modality=modality,
            extra_args=tuple(extra_args),
            custom_command=tuple(custom_command),
            speculative=speculative,
            enforce_eager=enforce_eager,
            cudagraph_capture_sizes=(
                tuple(cudagraph_capture_sizes) if cudagraph_capture_sizes else None
            ),
            kv_dtype=kv_dtype or None,
            quantization=quantization or None,
            speculative_tokens=speculative_tokens,
            trust_remote_code=bool(trust_remote_code),
            engine_options=engine_options,
            original_window=original_window,
        )
        record = _Record(deployment=deployment)
        share = self._launch_utilization(record)
        kv_bytes = self._launch_kv_cache_bytes(record)
        nccl_env = self._nccl_env_for(plan, name, dict(engine_options.env))
        starts = self.adapter.preview(
            plan, shape, runtime, ctx, max_seqs,
            served_name=name,
            port=self.adapter.base_port,
            gpu_memory_utilization=share,
            kv_cache_memory_bytes=kv_bytes,
            speculative=speculative,
            extra_args=tuple(extra_args),
            custom_command=tuple(custom_command),
            enforce_eager=enforce_eager,
            cudagraph_capture_sizes=deployment.cudagraph_capture_sizes,
            kv_dtype=kv_dtype or None,
            quantization=quantization or None,
            nccl_env=nccl_env,
            runtime_api_key=None,
            revision=revision,
            speculative_tokens=speculative_tokens,
            trust_remote_code=bool(trust_remote_code),
            engine_options=engine_options,
            original_window=original_window,
            image=self.adapter.image_for(runtime, plan.node_ids) or None,
        )
        head = starts[0]
        return {
            "argv": list(head.argv),
            # Names only: the key, and anything an operator put in `env`,
            # never leave the record this way.
            "env_names": sorted(name for name, _ in head.env),
            "image": head.image,
            "gpu_memory_utilization": share,
            "kv_cache_memory_bytes": kv_bytes,
            "nccl_env": dict(nccl_env),
            "notes": [
                "The launch adds a per-deployment API key and picks the port; "
                "both are omitted here."
            ],
        }

    def _stop_launching(self, record: _Record, workload_id: str, hosts: list[str]) -> None:
        """Stop a workload that never became ready, and say so when its node
        did not confirm: the engine may still hold the card."""
        ok, output = self.adapter.stop(workload_id, hosts=hosts)
        if ok:
            return
        detail = (
            "stop requested while the backend was still loading, and the node agents did not "
            "confirm it. Workload %s may still be running on %s: docker ps --filter "
            "label=io.derate.workload=%s\n%s"
            % (workload_id, ", ".join(hosts) or "its hosts", workload_id, output.strip())
        )
        with self._lock:
            record.deployment.last_error = detail
            self.store.save(record.deployment, record.handle)
        self.bus.emit(
            ev.STOP_ESCALATED,
            deployment_id=record.deployment.deployment_id,
            served_name=record.deployment.served_name,
            workload_id=workload_id,
            hosts=hosts,
            detail=detail,
        )

    def stop(self, deployment_id: str, *, reason: str | None = None) -> None:
        """Tear down through the node agents and wait for confirmation.

        A stop that does not confirm inside the budget escalates: the record
        goes to STOPPED because we are no longer tracking it, but last_error
        names exactly what was left behind on which hosts, and a
        stop_escalated event goes out so a human sees it.
        """
        with self._lock:
            record = self._records.get(deployment_id)
            if record is None:
                raise KeyError("no such deployment: %s" % deployment_id)
            if record.deployment.state in TERMINAL:
                return
            launching = record.deployment.state is S.LAUNCHING
            # Under the lock that reads the workload: the launch looks for this
            # flag as it records one, so one of the two always stops it.
            record.stop_requested |= launching
            if not launching:
                self._transition(record, S.STOPPING)
            workload_id = record.workload_id
            hosts = record.hosts

        if launching:
            # The lifecycle has no LAUNCHING -> STOPPING edge; a launch is not
            # cancellable in the model. But leaving the container running
            # because the diagram has no arrow for it would orphan a workload,
            # which is worse than any labelling question. So tear it down and
            # land in FAILED, which is legal, with a last_error that says this
            # was a request rather than a crash. The intent was written first:
            # the stop itself makes the engine print a traceback the ready-
            # waiter reads as fatal, and that path must find the flag set.
            with self._lock:
                if record.deployment.state is S.LAUNCHING:
                    record.deployment.last_error = ev.STOP_DURING_LAUNCH_ERROR
            if workload_id:
                self._stop_launching(record, workload_id, hosts)
            with self._lock:
                if record.deployment.state is S.LAUNCHING:
                    self._transition(record, S.FAILED, reason=ev.OPERATOR_STOP_REASON)
            return

        left_behind: str | None = None
        kill_detail: str | None = None
        if workload_id:
            ok, output = self.adapter.stop(workload_id, hosts=hosts)
            deadline = self._clock() + self.stop_confirm_timeout_s
            # M-16: is_running() is three-valued. "confirmed" means we have
            # positive evidence of a stop -- an explicit False -- not merely
            # the absence of a True. An unknown (a node that could not be
            # asked) must keep us in the retry loop rather than declaring victory.
            confirmed = ok and self.adapter.is_running(workload_id, hosts=hosts) is False
            while not confirmed and self._clock() < deadline:
                time.sleep(1.0)
                confirmed = self.adapter.is_running(workload_id, hosts=hosts) is False
            if not confirmed:
                # Second tier. The agents have said what they can and the
                # workload is still holding the pool; signalling its processes
                # directly is the only thing left. This fires only on an
                # explicit operator stop -- the rule at the top of this file, that
                # memory pressure never kills, is about the watch loop and still
                # stands.
                killed, kill_detail = self._kill_through_agents(record, workload_id)
                if killed:
                    confirmed = self.adapter.is_running(workload_id, hosts=hosts) is not True

            if not confirmed:
                left_behind = (
                    "the node agents did not confirm the stop within %.0fs. Workload %s "
                    "may still be running on %s: docker ps --filter "
                    "label=io.derate.workload=%s\n%s"
                    % (
                        self.stop_confirm_timeout_s,
                        workload_id,
                        ", ".join(hosts) or "its hosts",
                        workload_id,
                        output.strip(),
                    )
                )
                if kill_detail:
                    left_behind += "\n\nForce kill: %s" % kill_detail
                self.bus.emit(
                    ev.STOP_ESCALATED,
                    deployment_id=deployment_id,
                    served_name=record.deployment.served_name,
                    workload_id=workload_id,
                    hosts=hosts,
                    detail=left_behind,
                )
            elif kill_detail:
                # It did stop, but not gracefully. An operator who is about to
                # relaunch needs to know a SIGKILL happened here: an abrupt
                # teardown is where a half-written cache or a wedged driver
                # comes from, and this is the only record that it did.
                left_behind = (
                    "the node agents did not confirm the stop within %.0fs, so the "
                    "backend was killed on its nodes. %s"
                    % (self.stop_confirm_timeout_s, kill_detail)
                )
                self.bus.emit(
                    ev.STOP_ESCALATED,
                    deployment_id=deployment_id,
                    served_name=record.deployment.served_name,
                    workload_id=workload_id,
                    hosts=hosts,
                    detail=left_behind,
                )

        with self._lock:
            if left_behind:
                record.deployment.last_error = left_behind
            self._transition(record, S.STOPPED, reason=reason)

    def _kill_through_agents(
        self, record: _Record, workload_id: str | None
    ) -> tuple[bool, str | None]:
        """Last resort: signal this deployment's processes on their own nodes.

        Returns (killed_anything, detail). Every failure mode here is answered
        with a sentence rather than an exception -- this runs inside a stop the
        operator already asked for, and a traceback would replace a partial
        result with none at all.

        Reached only from :meth:`stop`, after the agents' stop has had its full
        confirmation budget. ``registry`` is None in unit tests and stub wiring,
        which skips the tier entirely and leaves the old behaviour exactly as it
        was.
        """
        if self.registry is None:
            return False, None
        node_ids = list(record.deployment.plan.node_ids or [])
        if not node_ids:
            return False, None

        urls_fn = getattr(self.registry, "agent_urls", None)
        token_fn = getattr(self.registry, "agent_token", None)
        if not callable(urls_fn) or not callable(token_fn):
            return False, None
        try:
            # include_local matters: on a single-Spark cluster the workload is
            # on the coordinator's own node, and excluding it would make this
            # tier a no-op in the most common topology there is.
            urls = urls_fn(include_local=True)
            # Each agent is shown only its own credential (identity.agent_token).
            tokens = {node_id: token_fn(node_id) for node_id in node_ids}
        except Exception:
            logger.exception("could not reach the registry for a force kill")
            return False, None
        if not all(tokens.values()):
            return False, "no cluster token is available, so the node agents could not be asked"

        port = record.handle.get("port")
        notes: list[str] = []
        killed = False
        import httpx

        with httpx.Client(timeout=AGENT_KILL_TIMEOUT_S) as client:
            for node_id in node_ids:
                url = urls.get(node_id)
                if not url:
                    notes.append("%s: no agent URL" % node_id)
                    continue
                base = url.rstrip("/")
                token = tokens[node_id]
                try:
                    res = client.get(
                        "%s/agent/processes" % base,
                        headers={"X-Derate-Token": token},
                    )
                    res.raise_for_status()
                    processes = res.json().get("processes") or []
                except Exception as exc:
                    notes.append("%s: could not read processes (%s)" % (node_id, exc))
                    continue

                targets = [
                    p
                    for p in processes
                    if matches_deployment(
                        p.get("command") or "", workload_id, port,
                        container_workload_id=p.get("workload_id"),
                    )
                ]
                if not targets:
                    notes.append("%s: nothing matched this deployment" % node_id)
                    continue

                for proc in targets:
                    pid = proc.get("pid")
                    try:
                        res = client.post(
                            "%s/agent/processes/%s/kill" % (base, pid),
                            headers={"X-Derate-Token": token},
                        )
                    except Exception as exc:
                        notes.append("%s: kill of pid %s failed (%s)" % (node_id, pid, exc))
                        continue
                    if res.status_code >= 400:
                        notes.append(
                            "%s: pid %s was refused (%s)" % (node_id, pid, res.text.strip()[:200])
                        )
                        continue
                    killed = True
                    try:
                        notes.append("%s: %s" % (node_id, res.json().get("detail", "killed")))
                    except Exception:
                        notes.append("%s: pid %s killed" % (node_id, pid))

        return killed, "; ".join(notes) if notes else None

    def _forget_surplus_terminal(self) -> None:
        """Drop all but the newest TERMINAL_RECORDS_KEPT finished records.

        The same rule and the same number `store.purge_surplus` applies to
        disk, so `get()` answers None for exactly the ids a restart would no
        longer rehydrate -- rather than the two disagreeing until the next
        boot. Live deployments are never dropped, whatever the count.

        Insertion order is the age order: `_records` is a dict and a record is
        inserted when it is created, so the oldest terminal entries are simply
        the earliest ones still present.
        """
        with self._lock:
            terminal = [
                did for did, rec in self._records.items()
                if rec.deployment.state in TERMINAL
            ]
            for did in terminal[: max(0, len(terminal) - TERMINAL_RECORDS_KEPT)]:
                self._records.pop(did, None)

    def list(self) -> list[Deployment]:
        with self._lock:
            return [r.deployment for r in self._records.values()]

    def get(self, deployment_id: str) -> Deployment | None:
        with self._lock:
            record = self._records.get(deployment_id)
            return record.deployment if record else None

    def set_serving(self, deployment_id: str, serving: bool) -> Deployment | None:
        """Offer this deployment on the API, or stop offering it.

        NOT a state transition, which is why it does not go through
        ``_transition``: the container is untouched, the process keeps
        running and keeps holding its GPU memory, and the FSM has nothing to
        say about it. What changes is whether ``targets.build_index`` treats
        it as a route -- the same seam a provider's ``enabled_models``
        allowlist uses, so ``/v1/models``, routing, the chat picker and the
        topology graph all move together.

        Persisted rather than held in the admission controller: those blocks
        are in-memory and ``reconcile()`` re-derives them twice a second, so a
        switched-off deployment would come back on the next restart -- or
        sooner.

        Returns the updated record, or ``None`` if there is no such
        deployment. Idempotent.
        """
        with self._lock:
            record = self._records.get(deployment_id)
            if record is None:
                return None
            deployment = record.deployment
            if deployment.serving == serving:
                return deployment
            deployment.serving = serving
            self.store.save(deployment, record.handle)
            return deployment

    def set_lifecycle(self, deployment_id: str, lifecycle: Lifecycle) -> Deployment | None:
        """Replace the deployment's lifecycle settings and persist them.

        Same shape as ``set_serving``: not a state transition. Returns the
        updated record, or ``None`` if there is no such deployment.
        """
        with self._lock:
            record = self._records.get(deployment_id)
            if record is None:
                return None
            deployment = record.deployment
            if deployment.lifecycle == lifecycle:
                return deployment
            deployment.lifecycle = lifecycle
            self.store.save(deployment, record.handle)
            return deployment

    def handles(self) -> dict[str, dict]:
        """The launcher's handle behind each record, for callers that must
        match a running container back to a deployment.

        Deliberately not on ``DeploymentPort``: section 4.7's protocol is
        frozen at launch/stop/list/get, and the gateway reaches this through a
        ``getattr`` so a port without it (the stubs) degrades to "nothing is
        attributable" rather than failing. Only the fields an outside caller
        can act on -- never the runtime key.
        """
        with self._lock:
            return {
                deployment_id: {
                    "workload_id": record.handle.get("workload_id"),
                    "port": record.handle.get("port"),
                    "hosts": list(record.handle.get("hosts") or []),
                    "engine_version": record.handle.get("engine_version"),
                }
                for deployment_id, record in self._records.items()
            }

    def runtime_api_key(self, deployment_id: str) -> str | None:
        """The bearer this deployment's engine requires, or None when it was
        launched before keys existed (H3). Reached through a ``getattr`` from
        gateway/targets.py and nowhere else; never on the Deployment."""
        with self._lock:
            record = self._records.get(deployment_id)
            return record.handle.get("runtime_api_key") if record else None

    def progress(self) -> dict[str, dict[str, object]]:
        """What each still-launching deployment is doing, by deployment id.

        Reached through a ``getattr`` from the gateway for the same reason
        ``handles`` is: section 4.7's DeploymentPort is frozen at
        launch/stop/list/get, and a port without this (the stubs) must degrade
        to "no phase reported" rather than break the activity endpoint.

        Only LAUNCHING records. A deployment that is serving is described by
        its state, and a phase left over from how it got there would be a
        stale sentence rendered as a live one.
        """
        with self._lock:
            return {
                deployment_id: record.progress.as_dict()
                for deployment_id, record in self._records.items()
                if record.progress is not None
                and record.deployment.state is S.LAUNCHING
            }

    def _archive_log(self, record: _Record) -> None:
        """Write this failed launch's log somewhere the next attempt cannot reach.

        Called on the way into FAILED, so the launch's own lines are still in
        the buffer -- but that buffer stops being FED at the READY transition
        (see log_tail's own docstring), not cleared, so for a deployment that
        crashed after reaching READY it holds only stale launch-time output;
        the crash itself is in the post-mortem tail `_post_mortem` appends to
        `last_error` from the node's own log file, which outlives the
        container.

        The file is self-contained -- what was being launched, what killed it,
        then every line -- because the person opening it has a deployment id
        and a question, not this process's memory.

        Never raises. An unwritable state directory costs the evidence, which
        is bad; failing the launch that is already failing, to report it, is
        worse, and it would be reported as the launch's own error.
        """
        deployment = record.deployment
        with self._lock:
            lines = list(record.log_lines)
            last_error = _scrub_key(record, deployment.last_error or "")
        if not lines and not last_error:
            return
        # The launcher's output, once: it is already under "why it failed".
        rest = not_in_launcher_dump(last_error, lines)
        heading = (
            "--- the launch, as it was printed ---" if len(rest) == len(lines)
            else "--- printed besides the launcher's output above ---"
        )
        lines = rest
        header = [
            "deployment: %s" % deployment.deployment_id,
            "model:      %s" % deployment.shape.model_id,
            "served as:  %s" % deployment.served_name,
            "runtime:    %s" % deployment.runtime,
            "nodes:      %s" % ", ".join(deployment.plan.node_ids),
            "",
            "--- why it failed ---",
            last_error.strip(),
        ] + (["", heading] if lines else [])
        try:
            self.failed_log_dir.mkdir(parents=True, exist_ok=True)
            path = self.failed_log_dir / (
                "%s.log" % safe_deployment_id(deployment.deployment_id)
            )
            path.write_text("\n".join(header + lines) + "\n")
            self._prune_failed_logs()
        except Exception:
            logger.warning(
                "could not keep the log for %s", deployment.deployment_id, exc_info=True
            )

    def _prune_failed_logs(self) -> None:
        """Newest FAILED_LOGS_KEPT, by the time each was written."""
        kept = sorted(
            self.failed_log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        for stale in kept[FAILED_LOGS_KEPT:]:
            stale.unlink(missing_ok=True)

    def _archived_log(self, deployment_id: str, *, limit: int) -> list[str]:
        """The kept lines for *deployment_id*, or none. Never raises."""
        try:
            path = self.failed_log_dir / ("%s.log" % safe_deployment_id(deployment_id))
        except ValueError:
            return []
        try:
            return path.read_text().splitlines()[-limit:]
        except FileNotFoundError:
            return []
        except Exception:
            logger.warning("could not read the kept log %s", path, exc_info=True)
            return []

    @staticmethod
    def _nccl_env_for(
        plan: ParallelismPlan,
        served_name: str | None = None,
        override: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """NCCL settings for this launch, or an empty dict.

        Read from `DERATE_NCCL_ENV` per launch rather than cached, so a value
        an operator has just measured applies to the next deployment without
        a coordinator restart.

        **There is no default here and there must not be one.** A tensor
        parallel decode step moves ~5.6 KB per exchange and pays dozens of
        exchanges, so the wire cost is per-collective overhead rather than
        bytes, and NCCL_PROTO/NCCL_MIN_NCHANNELS plausibly move it. Plausibly
        is not measured: nothing in this project has ever timed a collective
        on this fabric, forcing the small-message protocol would slow the
        large-message path prefill uses, and a constant in here would be the
        guess the rest of this module refuses to make. `tests/nccl_sweep.py`
        is what turns it into a number.

        Single-rank plans get nothing: there is no communicator to configure,
        and `nccl_env_refusal` says so rather than setting it anyway.
        """
        world = max(1, plan.tensor_parallel * plan.pipeline_parallel * plan.data_parallel)
        if world <= 1:
            return {}

        # Measured first, operator second. A record is a fact about THIS pair
        # of machines -- `measurements.tuning_env` returns `{}` for a pair,
        # image or library version nobody has measured, which is the ordinary
        # case and leaves the launch exactly as it has always been.
        #
        # Every pair the plan spans has to agree. A value measured on A<->B is
        # not a fact about A<->C, and one environment covers the whole job, so
        # a disagreement means there is no single answer and the honest one is
        # to apply nothing.
        measured: dict[str, str] = {}
        nodes = list(plan.node_ids or ())
        pairs = [(a, b) for i, a in enumerate(nodes) for b in nodes[i + 1:]]
        if pairs:
            # What KIND of traffic this served model actually gets, from its
            # own `vllm:prompt_tokens_total` vs `vllm:generation_tokens_total`.
            # "balanced" until it has run once, which is the honest default:
            # nothing is known about a model nobody has sent anything to.
            prefer = (
                measurements.preference_for(served_name) if served_name else "balanced"
            )
            found = [measurements.tuning_env(a, b, prefer=prefer) for a, b in pairs]
            if found and all(f == found[0] for f in found):
                measured = dict(found[0])
            elif any(found):
                logger.info(
                    "not applying NCCL tuning for %s: the pairs disagree (%s)",
                    "+".join(nodes), found,
                )

        # The operator's own setting wins outright. It is the escape hatch for
        # a value measured since, or one this box needs for a reason no sweep
        # captured.
        # The request's own `engine_options.env` wins over both.
        merged = {
            **measured,
            **parse_nccl_env(os.environ.get("DERATE_NCCL_ENV")),
            **(override or {}),
        }
        return merged

    def log_tail(self, deployment_id: str, *, limit: int = LOG_BUFFER_LINES) -> dict[str, Any]:
        """What this deployment's launcher and backend have said.

        Three sources, and the caller is told which one it got:

        ``"buffer"`` -- the lines the manager already streamed while the
        launch was in flight, served straight out of memory. Free, live, and
        safe to poll.

        ``"archive"`` -- the file written on the way into FAILED, for a
        launch that failed before this process last restarted. The buffer is
        memory, so for a failure older than the coordinator this is the only
        copy here.

        ``"read"`` -- the node agent's own tail of the container log, for a
        deployment we are no longer following. One bounded GET, read off the
        file the agent keeps beside the container (it outlives the container
        itself), so a serving deployment answers with what it is printing
        now rather than a recording of how it started.

        Reached through a ``getattr`` from the gateway like ``handles`` and
        ``progress``: §4.7's DeploymentPort is frozen, and a port without this
        answers "no log" rather than 500.
        """
        with self._lock:
            record = self._records.get(deployment_id)
            if record is None:
                # No record and possibly still a kept log: the records are
                # swept after a week and the file outlives nothing, but the
                # order of the two is not this method's business.
                kept = self._archived_log(deployment_id, limit=limit)
                if kept:
                    return {"lines": kept, "source": "archive", "workload_id": None}
                return {"lines": [], "source": "none", "workload_id": None}
            lines = list(record.log_lines)[-limit:]
            workload_id = record.workload_id
            hosts = record.hosts
            # Only while we are actually following it. The buffer stops at the
            # READY transition, so for a serving deployment it is a frozen
            # picture of how it started -- and answering "what is my backend
            # logging" with a recording of twenty minutes ago is worse than
            # spending a bounded read on the truth. A deployment that has
            # finished badly is the exception: its buffer holds the death, and
            # its container is usually gone, so a live read would come back
            # empty and lose the one thing worth keeping.
            following = record.deployment.state in (S.PLANNED, S.LAUNCHING)
            terminal = record.deployment.state in TERMINAL
        # A deployment we are following answers from memory even before it
        # has printed anything -- one held behind another launch on its node,
        # or adopted by reconcile() and not yet refilled -- so a screen keeps
        # polling for free rather than freezing on `none` or paying a `read`.
        if following or (lines and terminal):
            return {"lines": lines, "source": "buffer", "workload_id": workload_id}
        # The buffer is memory, so a coordinator that has restarted since the
        # failure has the record and none of the lines. The file written on
        # the way into FAILED is named as its own source rather than passed
        # off as the live read it is not.
        kept = self._archived_log(deployment_id, limit=limit)
        if kept:
            return {"lines": kept, "source": "archive", "workload_id": workload_id}
        if not workload_id:
            return {"lines": [], "source": "none", "workload_id": None}
        try:
            tail = _scrub_key(record, self.adapter.logs(
                workload_id, hosts=hosts, tail=limit, timeout=POST_MORTEM_READ_S
            ) or "")
        except Exception:
            logger.debug("could not read the log for %s", deployment_id, exc_info=True)
            return {"lines": [], "source": "none", "workload_id": workload_id}
        return {
            "lines": [ln for ln in (tail or "").splitlines() if ln.strip()][-limit:],
            "source": "read",
            "workload_id": workload_id,
        }

    # -- the rest of the deployment manager's surface ---------------------

    async def events(self) -> AsyncIterator[dict]:
        """State changes and OOM warnings. ``async for e in mgr.events():``"""
        async for event in self.bus.subscribe():
            yield event

    def reconcile(self) -> list[Deployment]:
        """Adopt what is still running, retire what is not.

        Called on startup. Reconciliation is rehydration, not transition: the
        state a record comes back in is chosen from evidence, and the FSM
        governs everything after that. This is the only place a state is set
        without an FSM check, and it happens once per record.
        """
        removed = self.store.purge_expired()
        if removed:
            logger.info(
                "garbage collected %d terminal deployment record(s) past the retention window",
                removed,
            )
        adopted: list[Deployment] = []
        for deployment, handle in self.store.load_all():
            record = _Record(deployment=deployment, handle=handle)
            was_state, was_error = deployment.state, deployment.last_error
            resolved, reason = self._evidence(record)
            deployment.state = resolved
            if reason:
                deployment.last_error = reason
            with self._lock:
                self._records[deployment.deployment_id] = record
            if resolved in TERMINAL:
                # Only when reconcile actually learned something. A blind
                # re-save rewrites the file, and `store.purge_expired` keys
                # TERMINAL_RETENTION_S off mtime -- "a record's file is
                # rewritten on every state change, so its mtime is exactly
                # when it settled". Rewriting an unchanged terminal record
                # makes that false and restarts the retention clock, so a
                # coordinator bounced more often than the window ages out
                # nothing at all and only the count cap does any work. Seen
                # on this box: 201 of 205 records shared one boot timestamp.
                if resolved is not was_state or deployment.last_error != was_error:
                    self.store.save(deployment, handle)
            else:
                self.store.save(deployment, handle)
                adopted.append(deployment)
            if resolved is S.LAUNCHING:
                # Container is up but not answering yet: finish waiting for it.
                self._spawn_ready_waiter(record)
            elif resolved is S.STOPPING:
                # A teardown was in flight when we went down. Finish it, on a
                # worker so one wedged host cannot stall the whole startup.
                self._spawn_stop_finisher(record)
            self.bus.emit(
                ev.RECONCILED,
                deployment_id=deployment.deployment_id,
                served_name=deployment.served_name,
                state=resolved.value,
                adopted=resolved not in TERMINAL,
                backend_url=deployment.backend_url,
                detail=reason,
            )
        if adopted:
            self.start()
        return adopted

    def adopt(
        self,
        *,
        shape: ModelShape,
        plan: ParallelismPlan,
        fit: FitResult,
        runtime: str,
        served_name: str,
        backend_url: str,
        context_length: int,
        max_concurrent_seqs: int,
        workload_id: str,
        node_address: str,
        port: int,
        modality: Modality = Modality.TEXT,
    ) -> Deployment | None:
        """Record a container this manager never launched. None if it is
        already recorded.

        The other half of :meth:`reconcile`'s exception: that method
        rehydrates state for a record already on disk, this creates the
        record in the first place, straight into READY and without an FSM
        check, for the same reason -- the evidence (a container already
        running, already identified by ``/v1/models``) is stronger than
        anything a transition could add. Callers are expected to have made
        that identification already; this does not re-probe.

        *shape*/*plan*/*fit* are real, not placeholders -- ``plan`` is built
        from the running process's own flags rather than the planner, and
        ``fit`` from the fit calculator's ordinary pure arithmetic against
        the static ceiling (never a live reading: the container's own
        allocation is already part of what "live" would report, which would
        make the number this call produces describe memory the process
        itself is holding). Both are honestly computed, just not decided in
        advance -- which is exactly what ``Deployment.origin`` exists to say
        rather than leave the caller to guess from a suspiciously-late
        ``started_at``.
        """
        with self._lock:
            if any(h.get("workload_id") == workload_id for h in self.handles().values()):
                return None
            deployment = Deployment(
                deployment_id=self._id_factory(),
                served_name=served_name,
                shape=shape,
                plan=plan,
                fit=fit,
                runtime=runtime,
                state=S.READY,
                backend_url=backend_url,
                context_length=context_length,
                max_concurrent_seqs=max_concurrent_seqs,
                started_at=self._clock(),
                last_error=None,
                modality=modality,
                origin=DeploymentOrigin.ADOPTED,
            )
            handle = {"workload_id": workload_id, "hosts": [node_address], "port": port}
            record = _Record(deployment=deployment, handle=handle)
            self._records[deployment.deployment_id] = record
            self.store.save(deployment, handle)
        self.bus.emit(
            ev.ADOPTED,
            deployment_id=deployment.deployment_id,
            served_name=deployment.served_name,
            model_id=shape.model_id,
            node_ids=list(plan.node_ids),
            backend_url=backend_url,
        )
        logger.info(
            "adopted %s (%s) on %s as %s, not launched by this coordinator",
            deployment.served_name,
            shape.model_id,
            node_address,
            deployment.deployment_id,
        )
        self.start()
        return deployment

    # -- lifecycle of the manager itself ----------------------------------

    def start(self) -> None:
        """Start the health and memory watch. Idempotent."""
        if not self._autostart:
            return
        with self._lock:
            if self._watch_thread is not None and self._watch_thread.is_alive():
                return
            self._stop_event.clear()
            self._watch_thread = threading.Thread(
                target=self._watch_loop, name="derate-watch", daemon=True
            )
            self._watch_thread.start()

    def close(self, timeout: float = 5.0) -> None:
        """Stop watching. Does not stop deployments; the node agents own those."""
        self._stop_event.set()
        thread = self._watch_thread
        if thread is not None:
            thread.join(timeout=timeout)
        self._watch_thread = None
        for worker in list(self._workers):
            worker.join(timeout=timeout)

    def __enter__(self) -> "DeploymentManager":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- launch worker ----------------------------------------------------

    def _note_progress(self, record: _Record, reading: LaunchProgress | None) -> None:
        """Fold a reading into the record, forwards only. See progress.advance."""
        if reading is None:
            return
        with self._lock:
            if record.deployment.state is not S.LAUNCHING:
                return  # it has settled; a late log line is not a phase any more
            record.progress = advance_progress(record.progress, reading)

    def _note_line(self, record: _Record, line: str, read: Callable[[str], Any]) -> None:
        """Keep the line, and read a phase out of it.

        One entry point for both halves of a launch -- the launcher's own
        output and the backend's log -- because they are one story to whoever
        is reading it, and they never overlap in time.

        Progress-bar frames collapse onto the earlier frame of the same bar
        rather than stacking up. tqdm redraws several times a second, so a
        download would otherwise fill the whole buffer with its own bar and
        push out the lines that say what happened. The search walks back only
        through a run of bar frames: huggingface_hub interleaves its file-count
        and byte bars, and a frame must never jump above a line printed after
        it. Blank lines -- tqdm's spacers between frames -- are not kept, and
        tqdm's cursor-up ends a line (`progress.clean_lines`).
        """
        # A runtime may echo its own environment; the key is in it.
        # Capped first: a runtime can print one unbounded line (R-4).
        for piece in clean_lines(line[:MAX_LINE_CHARS]):
            piece = _scrub_key(record, piece)
            with self._lock:
                buffer = record.log_lines
                slot = frame_slot(buffer, piece)
                if slot is None:
                    buffer.append(piece)
                else:
                    buffer[slot] = piece
            self._note_progress(record, read(piece))
            self._note_kv(record, piece)

    def _note_kv(self, record: _Record, line: str) -> None:
        """Keep what vLLM says one sequence's KV cache cost (`bench/kv_scrape.py`).

        The engine reports the pool derate handed it as a token count and a
        concurrency, or refuses with the bytes one sequence needs. Either is a
        measurement of the figure `fit/kv.py` estimates, saved so the next plan
        for the same model, engine build, KV dtype, context and split charges
        the measured figure instead. A launch that drafts is not recorded: its
        pool holds the draft's cache too. Nor is one carrying flags of the
        operator's own: they can size the pool, and dividing derate's intended
        pool by that engine's count filed a 1.3 GiB sequence as 30 MiB.
        """
        deployment = record.deployment
        if (
            deployment.runtime != "vllm" or "KV cache" not in line
            or deployment.speculative is not None or deployment.speculative_tokens
            or deployment.extra_args or deployment.custom_command
        ):
            return
        try:
            from backend.models.bench import engine_records, kv_scrape
            from backend.models.fit.calculator import memory_breakdown
            from backend.models.fit.kv import effective_kv_dtype

            reading = kv_scrape.read_line(line)
            if reading is None:
                return
            pool = self._launch_kv_cache_bytes(record) or 0
            measured = kv_scrape.bytes_per_sequence(reading, pool)
            version = kv_scrape.engine_version("vllm", deployment.image)
            key = kv_scrape.kv_key(deployment.kv_dtype)
            if not measured or not version or not key:
                return
            ran_on = kv_scrape.launch_key(
                deployment.engine_options, "vllm",
                [self.registry.get_node(n).profile for n in deployment.plan.node_ids])
            estimated = memory_breakdown(
                deployment.shape, deployment.plan, deployment.context_length, 1,
                effective_kv_dtype(deployment.kv_dtype or "auto", deployment.shape, "vllm"),
                ran_on["chunk_tokens"])[0].kv_cache
            if reading.context != deployment.context_length or not kv_scrape.believable(measured, estimated):
                return  # not this engine's account of this launch
            engine_records.save_kv(engine_records.KvRecord(
                model_id=deployment.shape.model_id,
                runtime="vllm",
                runtime_version=version,
                kv_dtype=key,
                context=reading.context,
                tensor_parallel=deployment.plan.tensor_parallel,
                pipeline_parallel=deployment.plan.pipeline_parallel,
                measured_seq_bytes=int(measured),
                estimated_seq_bytes=estimated,
                pool_bytes=int(pool),
                tokens=reading.tokens,
                max_concurrency=reading.max_concurrency,
                refused=reading.refused,
                deployment_id=deployment.deployment_id,
                measured_at=time.time(),
                **ran_on,
            ))
        except Exception:
            logger.debug("could not record the engine's KV figure", exc_info=True)

    #: Headroom added on top of `fit.breakdown.kv_cache` before it becomes
    #: `--kv-cache-memory-bytes`. Two measured shortfalls, both real, neither
    #: fixed by the fit gate's own arithmetic being "more correct":
    #:
    #: - vLLM allocates the cache in fixed-size blocks plus alignment, so a
    #:   figure computed as kv_bytes_per_token * context lands short of what
    #:   `_check_enough_kv_cache_memory` actually requires. Qwen3-4B-AWQ at
    #:   40960 tokens asked for exactly 16 tokens (one block) less than vLLM
    #:   needed; reproduced identically on a GPTQ and an fp16 checkpoint, so
    #:   it is the block rounding, not a per-model estimate being wrong.
    #: - Encoder-decoder shapes (Whisper family) undercount for a different
    #:   reason: the figure only prices decoder self-attention
    #:   (`ModelShape.is_encoder_decoder`, `fit/kv.py`), never the
    #:   cross-attention cache over the encoder's own output. openai/
    #:   whisper-base.en at 448 tokens asked for 5.5 MB against a measured
    #:   vLLM minimum of 0.03 GiB -- six times over, not one block.
    #:
    #: 50 MiB clears both: the block-rounding gap is a handful of MB at most,
    #: and whisper-base.en's cross-attention shortfall measured about 27 MB
    #: (5.5 MB supplied against a 32 MB vLLM minimum). Kept small rather than
    #: the 1 GiB first tried, because this is not free on a tight fit -- a
    #: plan the gate approved with less headroom than the margin can now ask
    #: the runtime for more than is free, trading the block-rounding crash for
    #: the one `deploy/utilization.py` describes at its own module docstring.
    KV_CACHE_LAUNCH_MARGIN_BYTES = 50 * 1024**2

    def _launch_kv_cache_bytes(self, record: _Record) -> int | None:
        """The KV cache to reserve outright, instead of one derived by profiling.

        `fit.breakdown.kv_cache` is what the gate approved this launch against
        -- this model, this context, this concurrency, per node -- and until
        now no runtime was ever told it. vLLM worked its own out as `device
        total x utilization` minus the DEVICE's free-memory drop across its own
        profiling, which is a number about whatever else the box was doing:
        a neighbour allocating in that window is billed here until the budget
        goes negative, and a neighbour *releasing* trips an assert. Both were
        seen on spark-26af in one afternoon, on identical commands minutes
        apart. Given the figure, the runtime skips that derivation entirely.

        `KV_CACHE_LAUNCH_MARGIN_BYTES` is added on top before it is handed
        over, because the bare figure has twice been measured short of what
        vLLM actually requires -- see that constant's own comment.

        Zero or missing returns None, and the runtime sizes its own cache as
        before: an embedding model has no KV cache, and a fit record without a
        breakdown is not a licence to ask for nothing -- which is what a
        literal zero would mean to the flag. No margin is added in this case
        either: there is nothing to round up, and handing a KV cache to a
        runtime that never asked for any is not a safety margin, it is a
        different request.
        """
        breakdown = getattr(record.deployment.fit, "breakdown", None)
        kv = getattr(breakdown, "kv_cache", 0) if breakdown is not None else 0
        try:
            kv = int(kv)
        except (TypeError, ValueError):
            return None
        if kv <= 0:
            return None
        # Qwen4's figure is already its physical allocation, rounded slot by
        # slot (fit/qwen4_cache.py), plus any draft cache: reserved exactly.
        if record.deployment.shape.qwen4_cache is not None:
            return kv
        return kv + self.KV_CACHE_LAUNCH_MARGIN_BYTES

    def _launch_utilization(self, record: _Record) -> float | None:
        """What share of the device this launch should ask the runtime for.

        The flag is a claim on the whole GPU, not a limit: the runtime refuses
        to start unless that share is free. A constant therefore asks for the
        same slice of the machine whatever is being launched, and on a node
        with neighbours it fails every time -- see deploy/utilization.py, which
        was written against three launches that died this way in a row, one of
        them a 0.5B model the fit gate had passed at 1.8 GiB into 24.0 GiB.

        The denominator is runtime-specific, and the two this project launches
        do not agree. vLLM's `--gpu-memory-utilization` is read against the
        device's LIVE TOTAL -- `profile.total_memory` is the probe's figure and
        does not always agree with what the runtime itself divides by. SGLang's
        `--mem-fraction-static` is read against the device's LIVE FREE memory
        *at the moment it starts loading*, not the total -- verified by reading
        sglang 0.5.12's own `model_runner_kv_cache_mixin.py::_profile_available_bytes`:

            rest_memory = post_model_load_memory - pre_model_load_memory * (1 - f)

        which rearranges to `pre_model_load_memory * f - weights_consumed`. On a
        DGX Spark running other work, free is a small fraction of total -- on
        the node a real launch hit this on, live total was ~120.6 GiB and live
        allocatable ~24.6 GiB raw (tighter still once host memory binds, see
        `registry.allocatable_or_none`). Handing sglang vLLM's denominator asks
        for the right RATIO of the wrong TOTAL: confirmed on a real launch of
        Qwen/Qwen3-0.6B on spark-26af, 2026-09-10 -- `--mem-fraction-static
        0.05`, sized against the ~120.6 GiB total, left sglang only a sliver of
        its own ~21.6 GiB in-container free memory to work with, which went
        negative once weights were subtracted and crashed in
        `init_memory_pool` with "Not enough memory." (the sglang engine's
        `Markers.fatal` previously had no marker for that crash either; fixed
        separately, and the two fixes are meant to land together -- better
        sizing makes this far less likely, the marker makes it visible if it
        still happens.)

        Nothing to divide by, or no node to ask, returns None and the
        adapter's own default stands -- the same way every other live reading
        in this system degrades rather than blocks.
        """
        node_ids = list(record.deployment.plan.node_ids)
        if not node_ids or self.registry is None:
            return None
        needed = record.deployment.fit.breakdown.total
        runtime = record.deployment.runtime
        smallest: float | None = None
        for node_id in node_ids:
            try:
                state = self.registry.get_node(node_id)
            except Exception:
                logger.debug("could not read %s for a utilization", node_id, exc_info=True)
                state = None
            if state is None or not getattr(state, "memory_total", 0):
                return None
            device = self._one_device(state, record.deployment.plan.gpu_ids)
            if device is not None:
                # Several cards: both flags are a share of ONE device, and the
                # node's figures are their sum -- dividing by it asked each
                # card for 1/N of what the rank needs. One card's total, and
                # the fullest chosen card's live headroom.
                total, live = device, self._live_rank_allocatable(
                    node_id, record.deployment.plan.gpu_ids
                )
                if live is None:
                    return None
                free = live
            else:
                total = state.memory_total
                live = self._live_allocatable(node_id)
                free = live if live is not None else max(0, total - (state.memory_used or 0))
            denominator = free if runtime == "sglang" else total
            if denominator <= 0:
                return None
            pool_share = self._sglang_discrete_share(record, node_id, state, device)
            if pool_share is not None:
                smallest = pool_share if smallest is None else min(smallest, pool_share)
                continue
            share = utilization_for(
                needed_bytes=needed,
                device_total_bytes=denominator,
                free_bytes=free,
                ceiling=guardrail_for(state.profile),
                free_headroom=DISCRETE_FREE_HEADROOM if is_discrete(state.profile) else FREE_HEADROOM,
            )
            # The plan runs on every node at once, and one flag covers them
            # all: the tightest node decides, or the launch starts on the
            # others and is refused on that one.
            smallest = share if smallest is None else min(smallest, share)
        return smallest

    def _sglang_discrete_share(
        self, record: _Record, node_id: str, state: Any, device: int | None
    ) -> float | None:
        """`--mem-fraction-static` for SGLang on one discrete card, or None.

        SGLang multiplies the fraction by the RAW free memory it measures
        after creating its CUDA context, and spends all of it on weights and
        the KV/state pool; CUDA graphs and workspaces come on top. The general
        formula divides the gate's whole total (overhead included) by the
        already-reduced allocatable figure, so it asks for more than the plan
        on both counts: RadixArk/Qwen4-35B-A3B-NVFP4 with DFlash2 on an RTX
        5090 got 0.90, filled 27.35 GiB of pool, and ended at 95% of the card
        -- the critical line, where the gateway stops admitting to it.

        Here the pool is the gate's total less `framework_overhead` (the term
        that models what a runtime allocates outside it, SGLang's outside-pool
        figure included -- engines/sglang::outside_pool, which the gate
        charged), plus the same KV launch margin vLLM gets. The denominator is
        the card's raw free memory less FRAMEWORK_OVERHEAD, which stands in
        for the context SGLang has already paid for when it measures -- the
        fullest card the plan uses on this node when it uses several, since
        one fraction covers them all. Every discrete node takes this path:
        the gate charged the outside-pool room whenever the plan has a
        discrete card (engines/sglang::outside_pool). GB10 keeps the general
        formula: it was measured there, and its free memory is shared with
        the host.
        """
        dep = record.deployment
        profile = getattr(state, "profile", None)
        outside = sglang_outside_pool(dep.runtime, [profile] if profile else [])
        if not any(outside):
            return None
        breakdown = dep.fit.breakdown
        overhead = int(getattr(breakdown, "framework_overhead", 0) or 0)
        pool = int(breakdown.total) - overhead + self.KV_CACHE_LAUNCH_MARGIN_BYTES
        raw_free = self._raw_free(node_id, state, device, dep.plan.gpu_ids)
        if raw_free is None:
            return None
        raw_free -= int(FRAMEWORK_OVERHEAD)
        if pool <= 0 or raw_free <= 0:
            return None
        # What SGLang allocates after its pool -- CUDA graphs, DFlash's verify
        # buffers, autotune workspaces -- is never left to the guardrail. At a
        # 98% plan the fraction came out 0.97, the pool left 1.06 GB, and graph
        # capture died asking for 32 MiB more; a working launch used ~1.2 GB
        # there. Capping the pool instead costs KV slots, which SGLang answers
        # by queueing rather than by failing to start.
        pool = min(pool, raw_free - outside.at(getattr(dep, "context_length", 0) or 0))
        return max(MIN_UTILIZATION, min(pool / raw_free, guardrail_for(profile)))

    def _raw_free(
        self, node_id: str, state: Any, device: int | None, gpu_ids: "tuple[int, ...] | None"
    ) -> int | None:
        """Free memory on the card SGLang will measure, before its own context.

        The node's own figures on a one-card machine. With several cards, the
        fullest card the plan uses: its total less what is in use on it, read
        from the registry's per-card headroom at a guardrail of 1.0
        (addressable less used). None when there is no such reading.
        """
        if device is None:
            return int(state.memory_total or 0) - int(state.memory_used or 0)
        cards = [g for g in state.profile.gpus if gpu_ids is None or g.index in gpu_ids]
        headroom = self._live_rank_allocatable(node_id, gpu_ids, guardrail=1.0)
        if not cards or headroom is None:
            return None
        card = min(cards, key=lambda g: g.total_memory)
        return int(card.total_memory) - max(0, int(card.addressable_memory) - int(headroom))

    @staticmethod
    def _one_device(state: Any, gpu_ids: "tuple[int, ...] | None") -> int | None:
        """One card's total on a multi-GPU discrete node, or None on a single
        pool (GB10, one card, CPU), where the node's own figures are the
        device's. The smallest chosen card, because one flag covers them all."""
        profile = getattr(state, "profile", None)
        if profile is None or getattr(profile, "gpu_count", 0) <= 1:
            return None
        if not is_discrete(profile):
            return None
        cards = [g for g in profile.gpus if gpu_ids is None or g.index in gpu_ids]
        if cards:
            return min(g.total_memory for g in cards)
        return int(state.memory_total) // profile.gpu_count

    def _live_rank_allocatable(
        self, node_id: str, gpu_ids: "tuple[int, ...] | None", guardrail: float | None = None
    ) -> int | None:
        """What one rank on *node_id* can get now: the registry's per-card
        reading, the same one the fit gate budgeted the rank with. At
        ``guardrail=1.0`` it is the fullest card's addressable less used."""
        probe = getattr(self.registry, "rank_allocatable_or_none", None)
        if not callable(probe):
            return None
        try:
            value = probe(node_id, gpu_ids) if guardrail is None else probe(
                node_id, gpu_ids, guardrail=guardrail)
        except Exception:
            logger.debug("could not read a rank's allocatable on %s", node_id, exc_info=True)
            return None
        return int(value) if value is not None else None

    def _live_allocatable(self, node_id: str) -> int | None:
        """*node_id*'s live allocatable bytes, read the one way the fit gate
        already trusts -- `registry.allocatable_or_none`, which additionally
        binds on live HOST memory on a GB10, usually the tighter constraint.

        Duck-typed rather than declared on `RegistryPort`: the port promises
        only `list_nodes`/`get_node`/`healthy_nodes`, so a registry stub that
        implements neither extra method (most test doubles) falls back to the
        caller's own cruder `memory_total - memory_used`, exactly as before
        this existed. `available_memory` is the older, always-answers variant,
        preferred second for the same reason `gateway/livefit.py::allocatable_map`
        prefers `allocatable_or_none` first: it can say "nobody has measured
        this" instead of a static ceiling wearing a live number's clothes.
        """
        probe = getattr(self.registry, "allocatable_or_none", None)
        if not callable(probe):
            probe = getattr(self.registry, "available_memory", None)
        if not callable(probe):
            return None
        try:
            value = probe(node_id)
        except Exception:
            logger.debug("could not read live allocatable for %s", node_id, exc_info=True)
            return None
        return int(value) if value is not None else None

    def _key_kwargs(self, record: "_Record") -> dict[str, str]:
        """`{"api_key": ...}` to splat into `self._probe`, or `{}` when the
        probe does not take one (see `_probe_accepts_api_key`)."""
        return _key_kw(record) if self._probe_accepts_api_key else {}

    def _health_kwargs(self, deployment: Any) -> dict[str, str | None]:
        """`{"health_path": ...}` to splat into `self._probe`, or `{}`.

        Empty, not `{"health_path": None}`, when `self._probe` does not
        accept the kwarg at all (`_probe_accepts_health_path` is False) --
        passing the key at all would raise a TypeError on an older `probe_fn`
        test double regardless of the value, so the key itself has to be
        absent, not merely `None`.

        Takes the deployment rather than a bare runtime string and reads it
        with `getattr(..., "runtime", None)`: some hanging-probe test doubles
        build a minimal stand-in object carrying only the fields their own
        test needs, and `.runtime` is not always one of them. A missing
        runtime degrades exactly like an unrecognised one, below.

        `EngineSpec.health_path` was dead data until this existed -- every
        runtime's value is `"/health"` today, matching `HEALTH_PATHS[0]`
        exactly, so wiring it in changes no launch's behavior now and stops a
        future runtime with a genuinely different liveness endpoint from
        being silently ignored the way this one was. `spec_for` raises
        `ValueError` on an unrecognised name; degrading to no override here
        follows the same rule as the probe call sites themselves -- a lookup
        failure must not crash the watch thread, only fall back to the old
        behavior.
        """
        if not self._probe_accepts_health_path:
            return {}
        runtime = getattr(deployment, "runtime", None)
        if not runtime:
            return {}
        try:
            return {"health_path": spec_for(runtime).health_path}
        except ValueError:
            return {}

    def _hold_starting(self, node_ids: tuple[str, ...], deadline: float) -> bool:
        """Wait until no other engine is starting on any of *node_ids*.

        **Two vLLM startups on one device corrupt each other's arithmetic.**
        The engine sizes its KV cache as

            requested   = device total x gpu_memory_utilization
            consumed    = free memory before the model - free memory after profiling
            available   = requested - consumed - transient peak

        and `consumed` is the *device's* free-memory drop, not this process's
        allocation. vLLM says so itself, above that subtraction: "we assume
        that the other processes using the same GPU did not change their
        memory usage during the profiling." A neighbour that allocates inside
        that window is charged to whoever is profiling, and when the total goes
        negative the engine dies with `No available memory for the cache
        blocks` -- advice to raise gpu_memory_utilization for a model that
        wanted 1.8 GiB and was billed for somebody else's 16.

        That is what happened on the first launch from a containerized node
        here: three attempts of the same 0.5B with the same command, the first
        two failing at two minutes each because an 8B was loading its weights
        inside their profiling window, the third succeeding once the device was
        quiet. Nothing about the model, the plan or the flags differed.

        So a node starts one engine at a time. It costs the wall-clock of
        launching two models at once, which was never real: the second one died
        and retried into the same race.

        Returns False if *deadline* passes first, which the caller turns into a
        refusal rather than a launch into a busy profiler.

        Still here after `--kv-cache-memory-bytes` landed, and for a narrower
        reason: vLLM no longer derives a budget at all, but sglang and the tts
        server still profile, and vLLM's startup check -- free >= total x
        utilization -- can still be lost to a neighbour that allocates first.
        That failure is fast and legible where the old one cost two minutes,
        so taking this gate off is now a small change rather than a risky one.
        It wants proving on hardware first.
        """
        with self._starting_cv:
            while any(node in self._starting for node in node_ids):
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return False
                self._starting_cv.wait(min(remaining, STARTING_GATE_POLL_S))
            self._starting.update(node_ids)
            return True

    def _release_starting(self, node_ids: tuple[str, ...]) -> None:
        """Let the next launch on these nodes begin. Idempotent."""
        with self._starting_cv:
            self._starting.difference_update(node_ids)
            self._starting_cv.notify_all()

    def _launch_worker(self, record: _Record, port: int) -> None:
        deployment = record.deployment
        # The wait for the node only. What follows has a clock per step, each
        # quoted by its own message: `adapter.launch` bounds the image and the
        # weights by its launch_timeout_s, and `_wait_for_ready` bounds the
        # engine from when its container exists. One clock for all of it took
        # a 19-minute download out of the engine's half hour, and stopped
        # Nemotron 3 Super while it was still loading with "backend did not
        # answer within 1800s" (spark-26af, 2026-12-15).
        deadline = self._clock() + self.ready_timeout_s

        # One engine at a time per node, for the whole of its startup -- see
        # _hold_starting for the arithmetic that makes two of them fatal to
        # each other.
        #
        # That lift has since landed: `_launch_kv_cache_bytes` below passes
        # `--kv-cache-memory-bytes`, so vLLM returns the fit gate's own figure
        # ("skipped memory profiling ... does not respect the
        # gpu_memory_utilization config") instead of deriving one from the
        # device's free-memory delta. What remains for this gate is sglang and
        # the tts server, which still profile, and vLLM's own startup check.
        nodes = tuple(sorted(set(deployment.plan.node_ids)))
        self._note_line(record, f"Waiting for a startup slot on {', '.join(nodes)}.", lambda _text: None)
        if not self._hold_starting(nodes, deadline):
            self._fail_launch(
                record,
                LaunchError(
                    "another model is still starting on %s. This one waited "
                    "%.0fs for the node and stopped rather than starting a "
                    "second engine inside the first one's memory profiling, "
                    "which is a launch that dies after minutes of work and "
                    "blames its own gpu_memory_utilization."
                    % (", ".join(nodes), self.ready_timeout_s),
                    raw="",
                ),
            )
            return
        try:
            self._launch_and_wait(record, port)
        finally:
            self._release_starting(nodes)

    def _launch_and_wait(self, record: _Record, port: int) -> None:
        """The launch itself, with the node held. Split out so the release in
        `_launch_worker` covers every way this returns."""
        deployment = record.deployment
        # After the gate, not before: this reads what the device has free, and
        # the answer is worthless while another engine is mid-profile.
        share = self._launch_utilization(record)
        if share is not None:
            logger.info(
                "launching %s at %.2f of the device (%.1f GiB is what the plan "
                "budgeted per node)",
                deployment.served_name,
                share,
                deployment.fit.breakdown.total / 1024**3,
            )
        try:
            kv_bytes = self._launch_kv_cache_bytes(record)
            result = self.adapter.launch(
                deployment.plan,
                deployment.shape,
                deployment.runtime,
                deployment.context_length,
                deployment.max_concurrent_seqs,
                served_name=deployment.served_name,
                port=port,
                gpu_memory_utilization=share,
                # The cache the plan costed, asked for by name. See
                # _launch_kv_cache_bytes: this is what takes the launch's
                # budget out of the hands of whatever else is on the device.
                kv_cache_memory_bytes=kv_bytes,
                # Read off the record rather than recomputed, exactly like the
                # plan and the fit above it: this is the decision the launch was
                # approved with, and a fresh resolve here could offer a
                # different one.
                speculative=deployment.speculative,
                enforce_eager=deployment.enforce_eager,
                cudagraph_capture_sizes=deployment.cudagraph_capture_sizes,
                # Off the record, like the plan and the fit: this is the width
                # the gate sized with, and re-reading a setting here could
                # hand the engine a different one.
                kv_dtype=deployment.kv_dtype,
                # Off the record for the same reason, and more so: this is the
                # width the WEIGHTS were priced at.
                quantization=deployment.quantization,
                # The image picked for these machines when the record was
                # made. Only when it is not what the launcher would pick now
                # -- the same rule as the fields below, so an adapter (or a
                # test double) that predates the field is called as before.
                **(
                    {"image": deployment.image}
                    if deployment.image
                    and deployment.image != self.adapter.image_for(deployment.runtime, deployment.plan.node_ids)
                    else {}
                ),
                # Recomputed here rather than stored: these are an operator's
                # current tuning, not a property of the deployment, and a
                # relaunch should pick up a value measured since.
                nccl_env=self._nccl_env_for(
                    deployment.plan,
                    deployment.served_name,
                    dict(deployment.engine_options.env),
                ),
                # Everything before the container exists is inside this call:
                # the image pull and the weights on every node. The launcher
                # reports each change as a line (kept) and as a reading (the
                # phase), so the record reads the way a person waits.
                on_output=lambda line: self._note_line(record, line, lambda _text: None),
                on_progress=lambda reading: self._note_progress(record, reading),
                deployment_id=deployment.deployment_id,
                extra_args=deployment.extra_args,
                custom_command=deployment.custom_command,
                runtime_api_key=record.handle.get("runtime_api_key"),
                revision=deployment.revision,
                speculative_tokens=deployment.speculative_tokens,
                # Only when opted in, so an adapter that predates the field
                # (and every launch that never asked) is called as before.
                **({"trust_remote_code": True} if deployment.trust_remote_code else {}),
                # Same rule: only a launch that asked passes these, so a test
                # adapter that predates the fields is called as before.
                **(
                    {
                        "engine_options": deployment.engine_options,
                        "original_window": deployment.original_window,
                    }
                    if deployment.engine_options != EngineOptions()
                    else {}
                ),
            )
        except LaunchError as exc:
            self._fail_launch(record, exc)
            return
        except Exception as exc:  # a node unreachable, permissions, anything else
            self._fail_launch(record, LaunchError(str(exc), raw=""))
            return

        with self._lock:
            record.handle.update(
                {
                    "workload_id": result.workload_id,
                    "hosts": result.hosts,
                    "head_host": result.head_host,
                    # The node that binds the port chose it; the pre-allocated
                    # hint above is overwritten by its answer.
                    "port": result.port,
                    "ranks": result.ranks,
                    "image": result.image,
                    "image_id": result.image_id,
                    "engine_version": result.engine_version,
                    "rendezvous": (
                        dataclasses.asdict(result.rendezvous) if result.rendezvous else None
                    ),
                }
            )
            deployment.backend_url = result.backend_url
            # What the image name resolved to on the head node, as the agent
            # reported it once the launch had pulled it (SC-05): "" when it
            # could not say.
            deployment.image_id = result.image_id or ""
            self.store.save(deployment, record.handle)
            stopped = record.stop_requested
        if stopped:
            # Stopped while its image or weights were still arriving: there was
            # no workload to stop yet, and the engine started after it.
            self._stop_launching(record, result.workload_id, result.hosts)
            return
        if deployment.image:
            # The record above is purged after hours; the gateway writes this
            # into the audit chain, beside the launch row (SC-05a).
            node_ids = list(getattr(deployment.plan, "node_ids", None) or [])
            self.bus.emit(
                ev.IMAGE_RESOLVED,
                deployment_id=deployment.deployment_id,
                served_name=deployment.served_name,
                image=deployment.image,
                image_id=deployment.image_id,
                node_id=node_ids[0] if node_ids else None,
            )

        self._wait_for_ready(record)

    def _spawn_stop_finisher(self, record: _Record) -> None:
        def finish() -> None:
            try:
                self.stop(record.deployment.deployment_id)
            except Exception:
                logger.exception(
                    "could not finish the in-flight stop of %s",
                    record.deployment.deployment_id,
                )

        thread = threading.Thread(
            target=finish,
            name="derate-stop-%s" % record.deployment.deployment_id,
            daemon=True,
        )
        self._workers.append(thread)
        thread.start()

    def _spawn_ready_waiter(self, record: _Record) -> None:
        thread = threading.Thread(
            target=self._wait_for_ready,
            args=(record,),
            name="derate-ready-%s" % record.deployment.deployment_id,
            daemon=True,
        )
        self._workers.append(thread)
        thread.start()

    def _follow_launch_log(self, record: _Record) -> Any:
        """Subscribe to the backend's own account of what it is doing.

        The container log is the only place the load onto the GPU is visible,
        and the runtime narrates itself in there -- the shard loader even
        counts its own shards. This module has always had the call and used it
        only for a post-mortem after a launch died, which is the one moment
        the information no longer helps anybody.

        A subscription rather than a poll: the node agent follows the
        container's log and streams each line as it is printed, so a reading
        is current rather than a tail taken every few seconds.
        """
        workload_id = record.workload_id
        if not workload_id:
            return None
        stream = getattr(self.adapter, "stream_logs", None)
        if not callable(stream):
            return None
        markers = spec_for(record.deployment.runtime).markers
        try:
            return stream(
                workload_id,
                hosts=record.hosts,
                tail=LOG_TAIL_LINES,
                on_line=lambda line: self._note_line(
                    record, line, lambda text: from_runtime_log(text, markers)
                ),
            )
        except Exception:
            logger.debug("could not follow the launch log", exc_info=True)
            return None

    def _wait_for_ready(self, record: _Record) -> None:
        """Wait for the engine to answer, for `ready_timeout_s` from now: the
        container exists when this is called, so the time is the engine's own."""
        deployment = record.deployment
        deadline = self._clock() + self.ready_timeout_s
        url = deployment.backend_url or ""
        last_reason = "no backend url"
        # The container exists, so the launcher's half of the story is over. Say
        # so before the first log read: the runtime spends its first seconds
        # importing torch without printing anything we know how to read, and
        # leaving the phase on "Preparing the machine" through that would
        # report the step that just finished as the one in progress.
        self._note_progress(
            record,
            LaunchProgress(
                phase="loading",
                status="the backend container is up; waiting for it to load the model",
                source="derate",
            ),
        )
        stream: Any = None
        attempts = 0
        polls = 0
        next_attempt = self._clock()
        try:
            while self._clock() < deadline and not self._stop_event.is_set():
                if deployment.state is not S.LAUNCHING:
                    return  # stopped or failed out from under us
                # Subscribe, or subscribe again if the follower died -- the
                # agent's follower is not always attached the instant the
                # container starts. Bounded, and before the probe because starting it
                # does not block: a log that cannot be followed at all costs
                # this launch a caption, not a subprocess every few seconds
                # for the next half hour.
                if (
                    (stream is None or not stream.alive)
                    and attempts < LOG_STREAM_ATTEMPTS
                    and self._clock() >= next_attempt
                ):
                    if stream is not None:
                        stream.close()
                    stream = self._follow_launch_log(record)
                    attempts += 1
                    next_attempt = self._clock() + LOG_STREAM_RETRY_S
                # `expect_model`: a 200 on this port is not proof the port is
                # ours. `_allocate_port` cannot see what a machine is already
                # running, and a stranger adopted here becomes a READY
                # deployment that routing sends real traffic to.
                healthy, reason = self._probe(
                    url,
                    timeout=self._ready_probe_timeout(),
                    expect_model=deployment.served_name,
                    **self._health_kwargs(deployment),
                    **self._key_kwargs(record),
                )
                if healthy:
                    with self._lock:
                        deployment.started_at = self._clock()
                        deployment.last_error = None
                        self._transition(record, S.READY)
                    return
                last_reason = reason or last_reason
                # The runtime saying it died. Caught from its own words before
                # the container check below sees the exit: the reason is the
                # runtime's own line, which names what to change; "backend did
                # not answer within 1800s" does not.
                died = record.progress
                if died is not None and died.fatal:
                    self._fail_launch(
                        record,
                        LaunchError(
                            "the backend died during startup: %s" % died.status,
                            raw="",
                            oom=is_oom(died.status),
                        ),
                        post_mortem=True,
                    )
                    return
                # The container dying during load is the common failure. Catch
                # it here rather than waiting out the full ready timeout.
                # M-16: only a definite False is death. None (a node that
                # could not be asked) is a miss at most; fall through and keep
                # polling instead of failing the launch out from under a host
                # that may still come back.
                if (
                    record.workload_id
                    and polls % READY_LIVENESS_EVERY == 0
                    and self.adapter.is_running(
                        record.workload_id, hosts=record.hosts, timeout=10.0
                    )
                    is False
                ):
                    self._fail_launch(
                        record,
                        LaunchError(
                            "backend exited during startup: %s" % last_reason, raw=""
                        ),
                        post_mortem=True,
                    )
                    return
                polls += 1
                if self._stop_event.wait(self.ready_poll_interval_s):
                    return
        finally:
            # Every exit from that loop, including the two returns that are
            # the normal ones. A follower left running holds a `docker exec`
            # session open on the node for as long as the container lives.
            if stream is not None:
                stream.close()
        if deployment.state is S.LAUNCHING:
            self._fail_launch(
                record,
                LaunchError(
                    "backend did not answer within %.0fs of its container starting: %s"
                    % (self.ready_timeout_s, last_reason),
                    raw="",
                ),
                post_mortem=True,
            )

    def _fail_launch(
        self, record: _Record, exc: LaunchError, *, post_mortem: bool = False
    ) -> None:
        deployment = record.deployment
        if record.stop_requested:
            # The operator asked for this. Whatever the engine printed on its
            # way out is not the reason, and nothing is left to post-mortem.
            exc, post_mortem = LaunchError(ev.STOP_DURING_LAUNCH_ERROR, raw=""), False
            reason = ev.OPERATOR_STOP_REASON
        else:
            reason = str(exc)
        detail = str(exc)
        raw = collapse_frames(exc.raw or "")
        if raw:
            detail = "%s%s%s" % (detail, LAUNCHER_OUTPUT_MARK, _scrub_key(record, raw))
        why = explain_failure(raw)
        if why:
            detail = f"{why}\n{detail}"
        with self._lock:
            deployment.last_error = detail
            if deployment.state in (S.LAUNCHING, S.READY, S.DEGRADED):
                self._transition(record, S.FAILED, reason=reason)
        self.bus.emit(
            ev.LAUNCH_FAILED,
            deployment_id=deployment.deployment_id,
            served_name=deployment.served_name,
            reason=str(exc),
            oom=exc.oom,
        )
        if exc.oom:
            self._emit_fit_miss(record, detail)
        elif post_mortem:
            self._post_mortem(record)
        # Last, so the file carries whatever the post-mortem added.
        self._archive_log(record)

    def _post_mortem(self, record: _Record) -> None:
        """Pull every rank's log tail and look for an OOM signature.

        Runs after the FAILED transition, never before it, so a slow node does
        not delay the state change the gateway is waiting on. The read is the
        agent's file beside the container, so it answers after the container
        itself is gone. Rank 0 first, then each other rank under its own
        heading, because a multi-node death is usually written on the worker
        that died first.
        """
        workload_id = record.workload_id
        if not workload_id:
            return
        tails = self.adapter.post_mortem(workload_id, hosts=record.hosts, tail=200)
        if not tails:
            return
        hosts = record.hosts
        sections: list[str] = []
        for rank in sorted(tails):
            # SGLang prints its ServerArgs, api_key included (R-2).
            text = _scrub_key(record, tails[rank]).strip()
            if not text:
                continue
            if rank > 0:
                host = hosts[rank] if rank < len(hosts) else "?"
                sections.append("--- rank %d on %s ---" % (rank, host))
            sections.append(text)
        tail = "\n".join(sections)
        if not tail:
            return
        with self._lock:
            record.deployment.last_error = "%s%s%s" % (
                record.deployment.last_error or "",
                BACKEND_LOG_MARK,
                tail,
            )
        if is_oom(tail):
            self._emit_fit_miss(record, tail)

    def _post_mortem_and_keep(self, record: _Record) -> None:
        """The post-mortem, then the log. One thread, in that order.

        `finally`, because a post-mortem that raises -- a node that has gone
        away -- is exactly when the lines already in the buffer are
        the only account of what happened.
        """
        try:
            self._post_mortem(record)
        finally:
            self._archive_log(record)

    def _emit_fit_miss(self, record: _Record, detail: str) -> None:
        """The most valuable telemetry this system produces.

        A launch that OOMs despite passing the fit gate means the fit
        calculator's estimate was low. Emitting the full breakdown next to the
        actual failure is what makes the next estimate better.
        """
        deployment = record.deployment
        breakdown = deployment.fit.breakdown
        # One author for the sentence. It used to exist only as lazy %-args in
        # the logger.error below, so an alert could not carry the gate's own
        # words without composing a second copy of them.
        summary = alerts.fit_miss_sentence(
            deployment.served_name, breakdown.total, deployment.fit.usable_per_node
        )
        self.bus.emit(
            ev.FIT_MISS,
            summary=summary,
            deployment_id=deployment.deployment_id,
            served_name=deployment.served_name,
            model_id=deployment.shape.model_id,
            dtype=deployment.shape.dtype,
            runtime=deployment.runtime,
            context_length=deployment.context_length,
            max_concurrent_seqs=deployment.max_concurrent_seqs,
            plan={
                "kind": deployment.plan.kind.value,
                "tensor_parallel": deployment.plan.tensor_parallel,
                "pipeline_parallel": deployment.plan.pipeline_parallel,
                "expert_parallel": deployment.plan.expert_parallel,
                "data_parallel": deployment.plan.data_parallel,
                "node_ids": list(deployment.plan.node_ids),
            },
            predicted_verdict=deployment.fit.verdict.value,
            predicted_reason=deployment.fit.reason,
            predicted_total=breakdown.total,
            predicted_breakdown={
                "weights": breakdown.weights,
                "kv_cache": breakdown.kv_cache,
                "activations": breakdown.activations,
                "comm_buffers": breakdown.comm_buffers,
                "replicated": breakdown.replicated,
                "framework_overhead": breakdown.framework_overhead,
            },
            usable_per_node=deployment.fit.usable_per_node,
            predicted_headroom=deployment.fit.headroom,
            actual_error=detail.strip()[-4000:],
        )
        logger.error("%s", summary)

    # -- the watch loop ---------------------------------------------------

    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception:
                logger.exception("deployment watch tick failed")
            if self._stop_event.wait(self.poll_interval_s):
                return

    def tick(self) -> None:
        """One pass of the health and memory watch. Exposed for tests."""
        nodes = self._node_states()
        with self._lock:
            records = [
                r for r in self._records.values() if r.deployment.state in SERVING
            ]
        probe_timeout = self._backend_probe_timeout(len(records))
        # M-15: probe every deployment's backend concurrently, not serially
        # in this loop. Gathering results first keeps every state mutation
        # below (memory severity, health_failures, transitions) on this one
        # thread under the usual lock discipline -- only the network I/O
        # runs off of it. See _probe_backends and the module comment by
        # DEATH_BOUND_S for why this is what keeps the bound independent of
        # how many deployments are watched.
        probe_results = self._probe_backends(records, probe_timeout)
        for record in records:
            self._check_memory(record, nodes)
            self._apply_backend_probe(record, probe_results.get(record.deployment.deployment_id))
            self._settle_state(record)

    def _ready_probe_timeout(self) -> float:
        """Per-path budget for the probe inside the readiness loop.

        This was the one probe in the file with no timeout of its own, so it
        took health.probe's 3.0s default across as many as three URLs --
        `/v1/models` first, then both HEALTH_PATHS -- and a bound-but-hanging
        port could spend 9s inside a loop whose caller asked to poll every 3.
        Nothing here has to be caught inside DEATH_BOUND_S the way the watch
        loop does, so the budget is simply the poll interval: an iteration
        costs about what the caller said it was willing to wait between them.
        """
        # +1 for the `/v1/models` identity read, which is tried before the
        # health paths rather than being one of them.
        per_path = self.ready_poll_interval_s / (len(HEALTH_PATHS) + 1)
        return max(MIN_PROBE_TIMEOUT_S, per_path)

    def _backend_probe_timeout(self, watched_count: int) -> float:
        """Per-path health-probe timeout that keeps DEATH_BOUND_S honest.

        See the module-level comment by DEATH_BOUND_S for the derivation.
        *watched_count* is accepted (and used by _probe_backends to size its
        thread pool) but deliberately does not shrink this timeout: probing
        happens concurrently across deployments now, so the number watched
        no longer lengthens a tick, and dividing the budget by it would only
        make individual probes flap on real, merely-slow backends for no
        bound-safety reason.
        """
        misses = max(1, self.health_fail_threshold)
        budget_per_tick = DEATH_BOUND_S / misses - self.poll_interval_s - PROBE_OVERHEAD_S
        per_path = budget_per_tick / max(1, len(HEALTH_PATHS))
        return max(MIN_PROBE_TIMEOUT_S, per_path)

    def _probe_backends(
        self, records: list[_Record], probe_timeout: float
    ) -> dict[str, tuple[bool, str | None]]:
        """Probe every record's backend_url concurrently.

        Serial probing here is exactly what let a hang on one deployment
        push every deployment probed after it later and later within the
        same tick, which is why the old per-deployment timeout had to shrink
        as watched_count grew -- see the module comment by DEATH_BOUND_S.
        Run concurrently, the whole phase costs about one deployment's worth
        of probing (~probe_timeout * len(HEALTH_PATHS)) no matter how many
        are watched, up to MAX_PROBE_WORKERS threads at once.

        Plain daemon threads rather than ThreadPoolExecutor deliberately:
        a pool's context manager (and plain .shutdown()) default to
        wait=True, which blocks on a genuinely-stuck worker regardless of
        any per-future timeout passed to .result() -- exactly the hang this
        method exists to bound. A daemon thread that is still stuck when we
        give up on it cannot block this method, tick(), or process exit; it
        is reaped whenever its underlying socket call eventually returns.

        Each thread also gets a hard join deadline on top of *probe_timeout*
        itself: the timeout a probe is given bounds each individual socket
        operation, not the call's total wall time, so without this a
        slow-drip responder could in principle keep resetting it and never
        return, even though no single recv() ever exceeded its own timeout.
        Hitting the hard deadline reports that record as unhealthy for this
        tick and moves on.
        """
        targets = [r for r in records if r.deployment.backend_url]
        if not targets:
            return {}
        hard_deadline = probe_timeout * max(1, len(HEALTH_PATHS))
        results: dict[str, tuple[bool, str | None]] = {}
        results_lock = threading.Lock()

        def run(record: _Record) -> None:
            try:
                outcome = self._probe(
                    record.deployment.backend_url,
                    timeout=probe_timeout,
                    expect_model=record.deployment.served_name,
                    **self._health_kwargs(record.deployment),
                    **self._key_kwargs(record),
                )
            except Exception as exc:  # a probe_fn must never crash the watch thread
                outcome = (False, "probe raised %s: %s" % (type(exc).__name__, exc))
            with results_lock:
                results[record.deployment.deployment_id] = outcome

        # Past the worker cap, rotate which window gets probed each tick so
        # no deployment is *permanently* unprobed: every backend is reached
        # within ceil(n / MAX_PROBE_WORKERS) ticks, stretching the death
        # bound by that factor rather than making it infinite for the tail.
        # Deployments outside this tick's window get no result, which
        # _apply_backend_probe treats as "nothing learned this tick".
        cap = max(1, MAX_PROBE_WORKERS)
        if len(targets) > cap:
            n = len(targets)
            start = self._probe_offset % n
            targets = (targets[start:] + targets[:start])[:cap]
            self._probe_offset = (start + cap) % n

        threads = []
        for record in targets:
            thread = threading.Thread(
                target=run,
                args=(record,),
                name="derate-probe-%s" % record.deployment.deployment_id,
                daemon=True,
            )
            thread.start()
            threads.append((thread, record))

        # One ABSOLUTE deadline for the whole phase, not a fresh allowance
        # per thread: joining serially with a per-thread timeout would let
        # k concurrent hangs cost k * hard_deadline in a single tick.
        deadline = time.monotonic() + hard_deadline
        for thread, record in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
            with results_lock:
                if record.deployment.deployment_id not in results:
                    results[record.deployment.deployment_id] = (
                        False,
                        "probe did not return within %.2fs (possible slow-drip "
                        "response or a blocked hostname lookup)" % hard_deadline,
                    )
        return results

    def _node_states(self) -> dict[str, NodeState]:
        if self.registry is None:
            return {}
        try:
            return {n.profile.node_id: n for n in self.registry.list_nodes()}
        except Exception:
            logger.exception("registry unavailable this tick")
            return {}

    def _check_memory(self, record: _Record, nodes: dict[str, NodeState]) -> None:
        deployment = record.deployment
        for node_id in deployment.plan.node_ids:
            state = nodes.get(node_id)
            if state is None:
                continue  # not in the registry yet; do not flap on startup

            was_unhealthy = node_id in record.unhealthy_nodes
            if not state.healthy:
                record.unhealthy_nodes.add(node_id)
                if not was_unhealthy:
                    self.bus.emit(
                        ev.NODE_UNHEALTHY,
                        deployment_id=deployment.deployment_id,
                        served_name=deployment.served_name,
                        node_id=node_id,
                    )
            else:
                record.unhealthy_nodes.discard(node_id)

            # M-13: this must share the gateway's admission-controller denominator
            # (gateway/admission.py), not the nameplate total. addressable_memory
            # is the GPU-reachable ceiling the fit calculator's usable_memory()
            # budget was computed against; total_memory is bytes the GPU can
            # never actually address. On GB10, addressable (119.7 GiB) is ~7%
            # below total (128 GiB), so dividing by total under-reads pressure
            # by that much and the two 95% watches would trip at different
            # real occupancy -- one denominator per fraction, shared everywhere
            # a fraction of "how full is this GPU" is computed. On a discrete
            # card that denominator is the card's own total instead -- see
            # `events.memory_fraction`, which admission.py shares.
            fraction = ev.memory_fraction(state)
            warn_at, critical_at = ev.memory_fractions(state.profile)
            severity = (
                "critical"
                if fraction >= critical_at
                else "warning"
                if fraction >= warn_at
                else "ok"
            )
            previous = record.node_severity.get(node_id, "ok")
            record.node_severity[node_id] = severity
            if severity == previous:
                continue

            common = {
                "deployment_id": deployment.deployment_id,
                "served_name": deployment.served_name,
                "node_id": node_id,
                "memory_used": state.memory_used,
                # Same denominator the pct was computed against (M-13): the
                # GPU-reachable ceiling, not the nameplate total.
                "addressable_memory": state.profile.addressable_memory,
                "memory_used_pct": round(fraction * 100.0, 1),
            }
            if severity == "critical":
                # The gateway stops admitting. We do not kill: shedding load
                # is recoverable, killing a loaded model is not.
                self.bus.emit(
                    ev.MEMORY_CRITICAL,
                    severity="critical",
                    admitting=False,
                    threshold_pct=critical_at * 100.0,
                    **common,
                )
            elif severity == "warning":
                self.bus.emit(
                    ev.MEMORY_WARNING,
                    severity="warning",
                    admitting=record.admitting(),
                    threshold_pct=warn_at * 100.0,
                    **common,
                )
            else:
                self.bus.emit(
                    ev.MEMORY_CLEARED,
                    severity="ok",
                    admitting=record.admitting(),
                    **common,
                )

    def _apply_backend_probe(
        self, record: _Record, result: tuple[bool, str | None] | None
    ) -> None:
        """React to a backend probe _probe_backends already gathered.

        Split from the probe itself (see tick() and _probe_backends) so the
        network call can run concurrently across deployments while every
        state mutation here still happens on the manager's single tick
        thread, under the same lock discipline as before -- concurrency was
        added to the I/O that used to make deployments wait on each other,
        not to the state transitions.
        """
        deployment = record.deployment
        if result is None:
            return  # no backend_url yet (or nothing to probe this tick)
        healthy, reason = result
        if healthy:
            record.health_failures = 0
            return
        record.health_failures += 1
        if record.health_failures < self.health_fail_threshold:
            return

        detail = "backend stopped answering: %s" % (reason or "unknown")
        self.bus.emit(
            ev.BACKEND_LOST,
            deployment_id=deployment.deployment_id,
            served_name=deployment.served_name,
            backend_url=deployment.backend_url,
            reason=detail,
            consecutive_failures=record.health_failures,
        )
        with self._lock:
            deployment.last_error = detail
            self._transition(record, S.FAILED, reason=detail)
        # Post-mortem after the transition, on its own thread: an SSH to a
        # wedged host must not hold up the next deployment's health check. The
        # log is kept once that has run, on the same thread and in that order,
        # so the file carries whatever the post-mortem found. A backend that
        # dies while serving is relaunched by the restart coordinator, so this
        # log has exactly the same short life as a failed launch's.
        threading.Thread(
            target=self._post_mortem_and_keep,
            args=(record,),
            name="derate-postmortem-%s" % deployment.deployment_id,
            daemon=True,
        ).start()

    def _settle_state(self, record: _Record) -> None:
        """READY <-> DEGRADED, according to what the watch just found."""
        deployment = record.deployment
        if deployment.state not in SERVING:
            return
        reasons = record.degraded_reasons()
        with self._lock:
            if reasons and deployment.state is S.READY:
                self._transition(record, S.DEGRADED, reason="; ".join(reasons))
            elif not reasons and deployment.state is S.DEGRADED:
                self._transition(record, S.READY, reason="pressure cleared")

    # -- helpers ----------------------------------------------------------

    def _transition(self, record: _Record, target: S, *, reason: str | None = None) -> None:
        """The only legal way to change a deployment's state."""
        deployment = record.deployment
        source = deployment.state
        fsm_check(deployment.deployment_id, source, target)
        if source is target:
            return
        deployment.state = target
        self.store.save(deployment, record.handle)
        if target in TERMINAL:
            # Here, not only in reconcile(): a week's retention swept once per
            # restart cannot hold against a retry loop that writes a record
            # every twenty seconds, and the pile it leaves is what a browser
            # then has to download. Costs a directory listing while the count
            # is under the cap.
            try:
                self.store.purge_surplus()
            except Exception:
                logger.warning("could not sweep terminal records", exc_info=True)
            # And the same cap in memory. Disk and the route were both bounded
            # while `self._records` was not, so the crash loop that wrote 200
            # files held 1,094 entries in this process -- the route's own limit
            # hid it. One rule, so a long-lived coordinator's memory matches
            # what a restart would rebuild.
            self._forget_surplus_terminal()
        self.bus.emit(
            ev.STATE_CHANGED,
            deployment_id=deployment.deployment_id,
            served_name=deployment.served_name,
            **{"from": source.value, "to": target.value},
            backend_url=deployment.backend_url,
            admitting=record.admitting() and target in SERVING,
            reason=reason,
            last_error=deployment.last_error,
        )
        logger.info(
            "deployment %s %s -> %s%s",
            deployment.deployment_id,
            source.value,
            target.value,
            " (%s)" % reason if reason else "",
        )

    def _find_conflict(
        self, served_name: str, model_id: str, node_ids: Iterable[str]
    ) -> tuple[Deployment, str] | None:
        """The live deployment standing in this launch's way, and which rule.

        Two rules, and they are scoped differently on purpose.

        The MODEL rule is scoped to the nodes this plan names: a node may not
        run the same model twice, because a second copy shares that node's GPU
        and unified memory with the first and the fit gate budgeted for one.
        Node granularity is the whole of it. A GB10 is one GPU per node and
        ``ParallelismPlan`` places by node id -- there is no finer unit to
        spend -- so "the same GPU" and "the same node" are one sentence here.
        A node that ever carries two separately assignable GPUs is a change
        this check has to learn about; nothing else in the manager would
        notice.

        The SERVED NAME rule is cluster-wide, and is checked before the node
        filter for exactly that reason. A served name is not a property of a
        node; it is the identity clients pass as ``"model"``, the key the
        gateway routes on and the caption the cluster floor draws. Scoping it
        by node let one name be launched twice on different machines, which
        put two bands with one caption on the floor and gave an operator two
        deployments to stop and no way to tell which one an answer came from.
        Replication is still available and still what the planner recommends
        when the spare machines are worth more as a second replica -- it just
        has to be asked for under its own name.

        The model rule is reported first when both apply, because telling an
        operator to pick another name for a copy that should not exist at all
        sends them the wrong way.

        Terminal deployments hold nothing. A FAILED or STOPPED record is
        history, and refusing a relaunch against one would make a node
        unusable until somebody pruned the store.
        """
        wanted = set(node_ids)
        name_clash: Deployment | None = None
        for record in self._records.values():
            d = record.deployment
            if d.state in TERMINAL:
                continue
            # Ahead of the node filter: this rule does not care where the
            # other deployment sits, only that it already answers to the name.
            if d.served_name == served_name and name_clash is None:
                name_clash = d
            if not set(d.plan.node_ids) & wanted:
                continue
            if d.shape.model_id == model_id:
                return d, "model"
        return (name_clash, "served_name") if name_clash is not None else None

    def _allocate_port(self) -> int:
        """The START of the head node's search, not the port. Our own records
        are not the whole truth about a port -- a runtime somebody else left
        running, or one of ours orphaned by a restart that forgot it, is
        invisible here -- so the node that binds it answers from this hint
        (`GET /agent/ports/free?start=`) and its answer is what the handle
        stores."""
        taken = {
            r.handle.get("port")
            for r in self._records.values()
            if r.deployment.state not in TERMINAL
        }
        port = self.adapter.base_port
        while port in taken:
            port += 1
        return port

    def _evidence(self, record: _Record) -> tuple[S, str | None]:
        """What state does the world say this persisted record is in?"""
        deployment = record.deployment
        if deployment.state in TERMINAL:
            return deployment.state, None
        if "cluster_id" in record.handle:
            # A record from before derate launched its own containers. Nothing
            # here can reach what the old launcher started; the operator can.
            return S.FAILED, sparkrun_cutover_error(record.handle)

        url = deployment.backend_url
        if url:
            # The restart path is where the adoption actually happened: the
            # port outlived the control plane, something else took it, and
            # this call handed the record straight to READY. The reason is
            # kept now instead of discarded, because "a stranger is on your
            # port" is the one thing here worth reporting.
            healthy, why = self._probe(
                url,
                expect_model=deployment.served_name,
                **self._health_kwargs(deployment),
                **self._key_kwargs(record),
            )
            if healthy:
                if deployment.state is S.STOPPING:
                    # A stop we never finished. Finish it.
                    return S.STOPPING, "stop was in flight when the control plane restarted"
                return S.READY, None
            if wrong_model(why):
                # Decisive, and the one case where the url itself is the fault
                # rather than the backend behind it. Retiring the record is
                # what breaks the loop: left LAUNCHING it keeps this url, the
                # ready-waiter keeps finding a stranger that answers, and a
                # restart re-adopts it. FAILED with the probe's own sentence
                # sends the operator to the server actually holding the port.
                return S.FAILED, why

        workload_id = record.workload_id
        # No workload id is UNKNOWN, not dead. `is_running` is three-valued and
        # says so in as many words -- "None is absence of evidence, not evidence
        # of death; callers must treat it as unknown, never as False" -- and a
        # record with no handle yet is the youngest one there is: the launch was
        # seconds old when the control plane went down, which makes it the most
        # likely to still be starting, not the least.
        #
        # Read as False it took the FAILED branch below and reported "launch did
        # not survive the control plane restart" about a container that
        # was alive and still loading. The control plane then forgot the port it
        # was on, so nothing would ever stop it: an orphan holding GPU memory
        # that only shows up in nvidia-smi, on a machine whose aggregate memory
        # reads N/A. Observed on the live box, which is why this is one token.
        running = (
            self.adapter.is_running(workload_id, hosts=record.hosts)
            if workload_id
            else None
        )
        if running:
            if deployment.state is S.STOPPING:
                return S.STOPPING, "stop was in flight when the control plane restarted"
            # Container up, backend silent: still loading, or just restarted.
            return S.LAUNCHING, "adopted mid-startup after a control plane restart"
        if running is None:
            # M-16: the node agents could not confirm liveness either way (a
            # node that could not be asked). That is absence of
            # evidence, not evidence of death -- unlike a definite False it
            # must not retire what may still be a live deployment. Adopt as
            # LAUNCHING so a ready-waiter keeps asking instead of declaring
            # it gone on the strength of one unanswered check.
            if deployment.state is S.STOPPING:
                return S.STOPPING, "stop was in flight when the control plane restarted"
            return (
                S.LAUNCHING,
                "the node agents could not confirm liveness after a control "
                "plane restart; treating as still starting",
            )

        if deployment.state is S.LAUNCHING:
            return S.FAILED, "launch did not survive the control plane restart"
        return S.STOPPED, "backend was gone when the control plane restarted"
