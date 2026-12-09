"""POST /api/plan/command and POST /api/plan/concurrency.

The command preview must be the launch's own rendering and refusal, and the
users chart's one-user point must be the Verdict card's number exactly.
"""

from __future__ import annotations

import dataclasses

import pytest

from backend.models.fit.calculator import bandwidth_ceiling_tps, predict_decode_tps
from tests.unit.test_deploy import make_manager
from tests.unit.test_speculative import _client, _plan_body

import tests.fixtures as fx


@pytest.mark.parametrize("kv", [0.0, 1.5e8, 3.2e9])
def test_one_user_ceiling_is_the_cards_decode_prediction_exactly(kv):
    for shape in (fx.GPT_OSS_120B,):
        assert bandwidth_ceiling_tps(shape, 273.0, kv, 1) == predict_decode_tps(shape, 273.0, kv)


def test_ceiling_each_falls_as_users_share_the_bandwidth():
    each = [bandwidth_ceiling_tps(fx.GPT_OSS_120B, 273.0, 2e8, u) for u in (1, 4, 16)]
    assert each[0] > each[1] > each[2] > 0


def _preview_client(tmp_path):
    client = _client()
    ctx = client.app.state.ctx
    ctx.deps = dataclasses.replace(ctx.deps, deployments=make_manager(tmp_path))
    return client


@pytest.mark.parametrize("parser", ["qwen3", "qwen4"])
def test_command_preview_carries_the_engine_flags(tmp_path, parser):
    with _preview_client(tmp_path) as client:
        runtimes = client.get("/api/runtimes")
        assert runtimes.status_code == 200, runtimes.text
        assert parser in next(
            row["reasoning_parsers"] for row in runtimes.json() if row["name"] == "vllm"
        )
        r = client.post(
            "/api/plan/command",
            json=_plan_body(engine_options={
                "reasoning_parser": parser,
                "max_num_batched_tokens": 4096,
                "async_scheduling": True,
            }),
        )
    assert r.status_code == 200, r.text
    body = r.json()
    argv = " ".join(body["argv"])
    assert "--max-num-batched-tokens" in argv and "4096" in argv
    assert "--reasoning-parser" in argv and parser in argv
    assert "--async-scheduling" in argv
    assert body["image"] and "recipe" not in body
    # Names only: the container's env is where the per-deployment key travels.
    assert all(isinstance(name, str) and "=" not in name for name in body["env_names"])
    assert body["notes"]
    assert isinstance(body["nccl_env"], dict)


def test_command_preview_refuses_a_vllm_option_on_sglang(tmp_path):
    with _preview_client(tmp_path) as client:
        r = client.post(
            "/api/plan/command",
            json=_plan_body(runtime="sglang", engine_options={"prefix_caching": True}),
        )
    assert r.status_code == 400, r.text
    assert "prefix_caching" in r.json()["error"]["message"]


@pytest.mark.parametrize("parser", ["qwen3", "qwen4"])
def test_command_preview_renders_a_parser_on_sglang(tmp_path, parser):
    with _preview_client(tmp_path) as client:
        r = client.post(
            "/api/plan/command",
            json=_plan_body(runtime="sglang", engine_options={
                "reasoning_parser": parser, "tool_call_parser": "qwen"}),
        )
    assert r.status_code == 200, r.text
    argv = r.json()["argv"]
    assert argv[argv.index("--reasoning-parser") + 1] == parser
    assert argv[argv.index("--tool-call-parser") + 1] == "qwen"
    assert "--enable-auto-tool-choice" not in argv


def test_concurrency_wall_drops_as_context_grows_and_one_user_is_the_card():
    small = {"model_id": "Qwen/Qwen3-30B-A3B"}
    with _client() as client:
        plan = client.post(
            "/api/plan", json=_plan_body(context=8192, concurrency=1, **small)
        ).json()
        r = client.post(
            "/api/plan/concurrency",
            json=_plan_body(contexts=[8192, 32768], max_users=16, **small),
        )
    assert r.status_code == 200, r.text
    body = r.json()
    walls = [s["wall_users"] for s in body["series"]]
    assert walls[0] > walls[1]
    first = body["series"][0]["points"][0]
    assert first["users"] == 1
    fit = plan["fit_live"] or plan["fit"]
    assert first["ceiling_tps_each"] == pytest.approx(fit["predicted_decode_tps"], abs=1e-3)
    assert "compute-bound" in body["caveat"]


def test_concurrency_rejects_a_bad_context_list():
    with _client() as client:
        r = client.post("/api/plan/concurrency", json=_plan_body(contexts=[]))
    assert r.status_code == 400
