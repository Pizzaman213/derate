"""Everything a launch does on a node before a container exists.

The image pull and the weights download, started together on every node and
polled until both are done; afterwards, for a GGUF, the path the file has
inside the cache mount. Each function works on ONE node through the
:class:`agentclient.AgentClient` and raises :class:`agentclient.AgentError`
naming it; ``launcher.py`` fans them out and turns the first failure into a
``LaunchError``. :class:`Reporter` is the one place the two launch callbacks
(``on_output`` lines, ``on_progress`` readings) are fed, once per change.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from backend.core import humanize
from backend.models.resolver.gguf_names import shard_names

from .agentclient import OLD_BUILD, AgentClient, AgentError, NodeRef, error_message, fan_out, is_old_build
from .engines.vllm.gguf import tokenizer_request, with_projector
from .flags import is_hub_gguf_blob

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from .command import LaunchContext
    from .engines import EngineSpec

logger = logging.getLogger(__name__)

WEIGHTS_POLL_S = 1.0
#: The container path the node's HuggingFace cache is mounted at
#: (``container.create_args``); a GGUF's host path is rebased onto it.
CACHE_MOUNT = "/cache/huggingface"

#: ``(repo, revision, patterns)`` as ``POST /agent/weights`` takes them.
WeightsRequest = tuple[str, "str | None", "list[str] | None"]


class Reporter:
    """Fans one reading out to the two callbacks a launch takes, once per
    change, so a poll that sees the same layer count twice says nothing."""

    def __init__(
        self, on_output: Callable[[str], None] | None, on_progress: Callable[[Any], None] | None
    ) -> None:
        self._on_output = on_output
        self._on_progress = on_progress
        self._last: str | None = None

    def progress(
        self, phase: str, status: str, *, fraction: float | None = None, eta_s: float | None = None
    ) -> None:
        if status == self._last:
            return
        self._last = status
        if self._on_output is not None:
            try:
                self._on_output(status)
            except Exception:  # noqa: BLE001 -- reporting never fails a launch
                logger.debug("launch output callback failed", exc_info=True)
        if self._on_progress is not None:
            # Imported here: `deploy/__init__` loads the whole manager, and
            # the manager is what imports the launcher.
            from backend.models.deploy.progress import LaunchProgress

            try:
                self._on_progress(LaunchProgress(
                    phase=phase, status=status, fraction=fraction, eta_s=eta_s, source="launcher",
                ))
            except Exception:  # noqa: BLE001
                logger.debug("launch progress callback failed", exc_info=True)


def weights_request(model_id: str, revision: str | None) -> WeightsRequest:
    """The whole repository for a model id; the one file plus its JSON for a
    hub GGUF blob (``flags.is_hub_gguf_blob`` decides) -- every file of it when
    llama.cpp split it, the first first, because the first is the one
    :func:`gguf_container_path` asks for and llama.cpp loads no other."""
    if is_hub_gguf_blob(model_id):
        repo, file = gguf_split(model_id)
        return repo, revision, [*shard_names(file), "*.json"]
    return model_id, revision, None


def gguf_split(model_id: str) -> tuple[str, str]:
    """``owner/repo/sub/file.gguf`` -> (``owner/repo``, ``sub/file.gguf``)."""
    owner, repo, rest = model_id.strip().split("/", 2)
    return f"{owner}/{repo}", rest


def container_path(host_path: str) -> str | None:
    """A GGUF's path inside the container, from its host path under the node's
    cache: everything from ``hub/`` on, rebased onto :data:`CACHE_MOUNT`."""
    marker = "/hub/"
    at = host_path.find(marker)
    if at < 0:
        return None
    return CACHE_MOUNT + host_path[at:]


def image_missing(spec: "EngineSpec", image: str, arch: str, error: str) -> str:
    """The pull-failure sentence: the engine, the architecture and the
    reference, and what would change it. The node is the error's prefix."""
    why = f" ({error})" if error else ""
    return (
        f"the {spec.name} image {image} could not be pulled for {arch or 'an unknown arch'}"
        f"{why}. Pull or build it on that node, or point {spec.default_image_env} at one "
        "that exists."
    )


def _short(image_id: str | None) -> str:
    text = str(image_id or "")
    return text.split(":", 1)[-1][:12] or "none"


def not_the_pinned_build(image: str, have: str | None, pinned: str) -> str:
    """The refusal for a node whose copy of the pinned tag is another build."""
    return (
        f"{image} on this node is not the pinned build (have {_short(have)}, pinned "
        f"{_short(pinned)}); re-pin or pull it"
    )


def prepare_node(
    agent: AgentClient,
    ref: NodeRef,
    ctx: "LaunchContext",
    weights: WeightsRequest | None,
    *,
    arch: str,
    deadline: float,
    report: Reporter,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    pinned_image_id: str | None = None,
    extras: Sequence[WeightsRequest] = (),
) -> str | None:
    """Pull the image and download the weights on *ref*, polling both until
    done; the image id afterwards. ``AgentError`` names what the node said.

    When the image came from a pin (``ctx.image_source == "pin"``) and the pin
    recorded the build it verified, a copy of the tag on this node that is
    a different build is refused rather than launched: the verification was
    of a build, not of a name, and a tag re-pointed since (or a node that
    built its own) is an image nobody proved. Absent, it is pulled and then
    held to the same check.
    """
    image = ctx.image
    check_pin = ctx.image_source == "pin" and bool(pinned_image_id)
    # A draft head published in its own repository is weights the engine
    # loads too, and the container runs HF_HUB_OFFLINE=1: download it here
    # with the target's, or a launch on a fresh node dies at load.
    draft = getattr(ctx.speculative, "model", None) if ctx.speculative is not None else None
    held = (agent.images_present(ref, [image]).get(image) or {})
    if check_pin and held.get("present") and held.get("image_id") != pinned_image_id:
        raise AgentError(ref.node_id, not_the_pinned_build(image, held.get("image_id"), pinned_image_id))
    pulling = not held.get("present")
    weights_job: str | None = None
    weights = with_projector(ctx.engine.name, ctx.shape, weights)
    if weights is not None:
        weights_job = _start_weights(agent, ref, weights)
    # What some launches need beside the weights: the base repository's config
    # and tokenizer for a GGUF on vLLM, and *extras*, a chosen function's file.
    extra = tokenizer_request(ctx.engine.name, ctx.shape)
    beside = [_start_weights(agent, ref, wanted) for wanted in (*([extra] if extra is not None else []), *extras)]

    if pulling:
        # The pull is polled by the client; the weights job rides along with
        # every reading, so neither waits for the other to finish first.
        def on_pull(job: dict) -> None:
            nonlocal weights_job
            _report_pull(ref, image, job, report)
            if weights_job is not None and _poll_weights(agent, ref, weights_job, report):
                weights_job = None

        try:
            agent.pull_image(ref, image, deadline=deadline, clock=clock, sleep=sleep, on_progress=on_pull)
        except AgentError as exc:
            if exc.code == "pull_failed":
                raise AgentError(
                    ref.node_id, image_missing(ctx.engine, image, arch, exc.message.split(": ", 1)[-1])
                ) from exc
            raise
    for job in (weights_job, *beside):
        while job is not None:
            if clock() >= deadline:
                raise AgentError(ref.node_id, "was still downloading weights when the launch deadline passed")
            if _poll_weights(agent, ref, job, report):
                break
            sleep(min(WEIGHTS_POLL_S, max(0.05, deadline - clock())))
    if draft and weights is not None and draft != weights[0]:
        draft_job: str | None = _start_weights(agent, ref, (draft, None, None))
        while draft_job is not None:
            if clock() >= deadline:
                raise AgentError(
                    ref.node_id, f"was still downloading the draft {draft} when the launch deadline passed")
            if _poll_weights(agent, ref, draft_job, report):
                break
            sleep(min(WEIGHTS_POLL_S, max(0.05, deadline - clock())))

    try:
        held = agent.images_present(ref, [image]).get(image) or {}
    except AgentError:
        return None
    if check_pin and pulling and held.get("present") and held.get("image_id") != pinned_image_id:
        raise AgentError(ref.node_id, not_the_pinned_build(image, held.get("image_id"), pinned_image_id))
    return held.get("image_id")


def _start_weights(agent: AgentClient, ref: NodeRef, weights: WeightsRequest) -> str:
    """Post one weights job to *ref*'s agent; its job id. ``AgentError`` names
    what the node refused."""
    repo, revision, patterns = weights
    status, payload = agent.post(
        ref, "/agent/weights",
        {"repo": repo, "revision": revision, "patterns": patterns, "resume_paused": True},
    )
    if is_old_build(status, payload):
        raise AgentError(ref.node_id, OLD_BUILD, status=status)
    if status != 202 or not isinstance(payload, dict):
        raise AgentError(ref.node_id, f"refused to download {repo}: {error_message(payload)}",
                         status=status)
    if payload.get("status") == "paused":
        raise AgentError(
            ref.node_id,
            f"the download of {repo} is paused; update this node agent or resume the download before launching",
        )
    if payload.get("status") == "error":
        raise AgentError(
            ref.node_id,
            f"the download of {repo} error: {payload.get('error') or 'no reason given'}",
        )
    return str(payload["job_id"])


def _report_pull(ref: NodeRef, image: str, job: dict, report: Reporter) -> None:
    """One pull reading as a progress line."""
    done, total = int(job.get("layers_done") or 0), int(job.get("layers_total") or 0)
    if job.get("state") == "done":
        report.progress("preparing", f"{ref.node_id}: pulled {image}", fraction=1.0)
        return
    report.progress(
        "preparing", f"{ref.node_id}: pulling {image} {done}/{total} layers",
        fraction=done / total if total else None,
    )


def _poll_weights(agent: AgentClient, ref: NodeRef, job_id: str, report: Reporter) -> bool:
    """One read of a weights job; True when it is finished."""
    status, job = agent.get(ref, f"/agent/weights/{job_id}")
    if status != 200 or not isinstance(job, dict):
        raise AgentError(
            ref.node_id,
            f"the download job vanished before it finished (did the node agent restart?): "
            f"{error_message(job)}",
            status=status,
        )
    state = job.get("status")
    if state in ("running", "paused", "queued", "downloading"):
        done = int(job.get("completed") or job.get("completed_bytes") or 0)
        total = int(job.get("total") or job.get("total_bytes") or 0)
        rate = job.get("rate_bps")
        paused = state == "paused"
        repo = job.get("repo_id") or "weights"
        action = f"download paused for {repo}" if paused else f"downloading {repo}"
        text = f"{ref.node_id}: {action} — {humanize.binary_bytes(done)}"
        fraction = min(1.0, max(0.0, done / total)) if total > 0 else None
        if fraction is not None:
            text += f" / {humanize.binary_bytes(total)} ({int(fraction * 100)}%)"
        if not paused and rate is not None and rate > 0:
            text += f" at {humanize.binary_bytes(float(rate))}/s"
        report.progress(
            "downloading", text,
            fraction=fraction,
            eta_s=None if paused else job.get("eta_s"),
        )
        return False
    if state == "done":
        report.progress("downloading", f"{ref.node_id}: weights are local", fraction=1.0)
        return True
    raise AgentError(
        ref.node_id,
        f"the download of {job.get('repo_id', 'the weights')} {state}: "
        f"{job.get('error') or 'no reason given'}",
    )


def gguf_container_path(
    agent: AgentClient,
    refs: Sequence[NodeRef],
    weights: WeightsRequest,
    *,
    deadline: float,
    clock: Callable[[], float],
) -> str:
    """Where the GGUF sits inside the cache mount, asked of every node; the
    nodes must agree, or the snapshot differs and the launch is refused."""
    repo, revision, patterns = weights
    file = shard_names((patterns or [""])[0])[0]  # llama.cpp loads a split from part 1 only
    params = {"repo": repo, "revision": revision, "file": file}
    answers = fan_out(
        refs,
        lambda ref: agent.get(ref, "/agent/weights/path", params=params),
        deadline=deadline,
        clock=clock,
    )
    paths: dict[str, str] = {}
    for ref, outcome in zip(refs, answers):
        if isinstance(outcome, Exception):
            raise outcome
        status, payload = outcome
        host_path = payload.get("path") if status == 200 and isinstance(payload, dict) else None
        if not host_path:
            raise AgentError(
                ref.node_id, f"{file} of {repo} is not in its cache after the download",
                status=status,
            )
        inside = container_path(str(host_path))
        if inside is None:
            raise AgentError(
                ref.node_id,
                f"{host_path} is not under a hub/ cache, so the container cannot see it at "
                f"{CACHE_MOUNT}",
            )
        paths[ref.node_id] = inside
    if len(set(paths.values())) != 1:
        raise ValueError(
            "the nodes hold different snapshots of %s: %s"
            % (repo, ", ".join(f"{n} has {p}" for n, p in paths.items()))
        )
    return next(iter(paths.values()))
