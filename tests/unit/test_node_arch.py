"""A launch runs the image built for the machine it lands on.

The DGX Spark images here are arm64/sm121-only; an x86 machine joined to the
same cluster has to get an amd64 image or its launch dies at `exec format
error` after every gate said yes. The release catalog answers that per
platform (`Drate_infrince/catalog.py`), and `platform.derive` is what turns a
profile into one -- an agent that reports no architecture is refused rather
than guessed at.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from backend.models.Drate_infrince import flags
from backend.models.Drate_infrince.command import render
from backend.models.Drate_infrince.container import create_args
from backend.models.Drate_infrince.images import image_for
from backend.models.Drate_infrince.platform import derive, platform_refusal
from backend.cluster.registry.probe import local_arch
from backend.cluster.registry.serde import profile_from_dict, profile_to_dict
from tests import fixtures as fx
from tests.unit.fakes import launch_ctx

VLLM = flags.ENGINES["vllm"]


def test_vllm_gets_upstream_on_amd64_and_the_spark_image_on_arm64(monkeypatch):
    monkeypatch.delenv("DERATE_VLLM_IMAGE", raising=False)
    # amd64 known by arch alone matches the first x86 row, derate's sm86 build
    # (upstream vLLM plus vllm-gguf-plugin); arm64 the GB10 one. One tag, a
    # build per platform, as with tts.
    assert image_for(VLLM, "amd64") == "ghcr.io/pizzaman213/derate/vllm-gguf:latest"
    assert image_for(VLLM, "arm64") == VLLM.default_image


def test_an_agent_that_reports_no_arch_is_refused_by_name(monkeypatch):
    """Today's image used to be the guess for an arch-less agent. A release
    row is written for a platform, so a machine that cannot say which it is
    gets the sentence naming the fix rather than an arm64 image."""
    monkeypatch.delenv("DERATE_VLLM_IMAGE", raising=False)
    assert image_for(VLLM, "") == VLLM.default_image  # a caller with no profile at all
    old = dataclasses.replace(fx.SPARK_01, node_id="old-agent", arch="")
    assert derive(old) == "old-agent runs an agent that does not report its architecture; update it"
    assert platform_refusal("sglang", old) == derive(old)


def test_the_env_override_beats_the_catalog_on_every_architecture(monkeypatch):
    monkeypatch.setenv("DERATE_VLLM_IMAGE", "example/any:1")
    assert image_for(VLLM, "arm64") == "example/any:1"
    assert image_for(VLLM, "amd64") == "example/any:1"


def test_a_runtime_with_no_image_for_the_machine_is_refused_by_name(monkeypatch):
    monkeypatch.delenv("DERATE_SGLANG_IMAGE", raising=False)
    monkeypatch.delenv("DERATE_LLAMACPP_IMAGE", raising=False)
    rtx = dataclasses.replace(fx.WS_3090, node_id="rtx", arch="amd64")
    reason = platform_refusal("sglang", rtx)
    assert reason is not None and "rtx (linux/amd64/cuda/8.6)" in reason and "releases.json" in reason
    # A multi-arch image runs anywhere, and platform_refusal asks only about
    # the image: the memory-pool refusal that keeps llamacpp off a GPU box is
    # `flags.placement_refusal`'s, asked first on every path.
    assert platform_refusal("llamacpp", rtx) is None
    assert image_for(flags.ENGINES["llamacpp"], "amd64") == "ghcr.io/ggml-org/llama.cpp:server"


def test_upstream_vllm_runs_with_the_engine_as_entrypoint_like_every_image(monkeypatch):
    """Upstream's ENTRYPOINT is `vllm serve`. The executor never relies on an
    image's own entrypoint: every container is created with `--entrypoint
    argv[0]`, so the amd64 image and the Spark image start the same way and
    the engine is PID 1 in both."""
    monkeypatch.delenv("DERATE_VLLM_IMAGE", raising=False)
    plan = fx.single_node_plan(fx.WS_3090.node_id)
    x86 = render(launch_ctx(plan=plan, image=image_for(VLLM, "amd64")), 0)
    arm = render(launch_ctx(plan=plan, image=image_for(VLLM, "arm64")), 0)
    assert x86.image == "ghcr.io/pizzaman213/derate/vllm-gguf:latest" and arm.image == VLLM.default_image
    for start in (x86, arm):
        args = create_args(start, hf_cache_root=Path("/cache"), uid_gid=(1000, 1000), infiniband=False)
        assert args[args.index("--entrypoint") + 1 :][:2] == ["vllm", start.image]


def test_arch_from_a_peer_is_one_of_two_names_or_unknown():
    base = profile_to_dict(fx.WS_3090)
    assert profile_from_dict({**base, "arch": "amd64"}).arch == "amd64"
    assert profile_from_dict({**base, "arch": "s390x"}).arch == ""
    assert profile_from_dict({k: v for k, v in base.items() if k != "arch"}).arch == ""
    assert profile_from_dict(profile_to_dict(dataclasses.replace(fx.SPARK_01, arch="arm64"))).arch == "arm64"


def test_the_kernels_names_map_to_image_platforms():
    assert local_arch("x86_64") == "amd64"
    assert local_arch("aarch64") == "arm64"
    assert local_arch("riscv64") == ""


def test_a_plan_whose_engine_has_no_image_on_any_machine_says_which_row_to_add(monkeypatch):
    """3090 bed, 2026-12-10: the model page pins Audio8-TTS to tts, which has
    no amd64 image; every machine was left out and the refusal said only "No
    machine here can run tts." The platform's own sentence names the fix."""
    from fastapi.testclient import TestClient

    from backend.serving.gateway.app import create_app
    from tests.unit.test_gateway import FakeRegistry, build_deps, node_state

    monkeypatch.delenv("DERATE_SGLANG_IMAGE", raising=False)
    rtx = dataclasses.replace(fx.WS_3090, arch="amd64")
    deps = build_deps(registry=FakeRegistry([node_state(rtx, memory_used_pct=20.0)]))
    with TestClient(create_app(deps)) as client:
        resp = client.post("/api/plan", json={"model_id": "Qwen/Qwen3-8B", "runtime": "sglang"})

    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "no_capacity" and err["param"] == "runtime"
    assert err["message"] == platform_refusal("sglang", rtx), err["message"]
    assert "releases.json" in err["message"]
