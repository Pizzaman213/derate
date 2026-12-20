"""vLLM's rotary tables, sized off a config (`resolver/rotary.py`).

Every expected size is what vLLM 0.35.0's own `get_rope` registered for that
config on a CPU (2026-12-15), so a wrong one is derate's reading, not a guess
about the engine."""

from __future__ import annotations

import copy
import json

import pytest

from backend.models.resolver import rotary
from backend.models.resolver.base_layout import with_base_layout
from backend.models.resolver.config_map import map_config
from backend.models.resolver.params import analytic_breakdown, reconcile
from backend.models.resolver.resolver import _shape_from
from tests.unit.test_cache_layout import DATA, mapped, shape_of

MIB = 2**20


def raw(name):
    return json.loads((DATA / f"{name}.config.json").read_text())


@pytest.mark.parametrize("name, mib", [
    ("gemma-4-31b-it", 384),  # 512 wide for the full layers, 256 for the windowed ones
    ("gemma-3-27b", 288),  # the full layers' table is stretched by their linear factor of 8
    ("llama-4-scout-w4a16", 2560),  # a 10M window
    ("qwen2.5-vl-7b", 125),  # four times the window, for a video's frames
    ("qwen4-35b-a3b", 512),  # the same four, over a quarter of the head
    ("gpt-oss-20b", 16),  # yarn: the original window times its factor
    ("deepseek-v3", 20),  # only the decoupled rotary part
    ("deepseek-v4-flash", 512),  # and that in fp32, stretched and plain
    ("lfm3-1.7b", 96),
    ("qwen3-next-80b-nvfp4", 32),
    ("nanbeige4.2-3b", 64),
    ("rwkv7-2.9b-world", 0),
    ("whisper-large-v3", 0),
])
def test_the_tables_are_the_size_vllm_builds(name, mib):
    assert mapped(name).position_table_bytes / MIB == pytest.approx(mib, abs=0.5)


def test_gemma3_keeps_its_second_table_when_the_config_drops_the_key():
    cfg = raw("gemma-3-27b")
    cfg.get("text_config", cfg).pop("rope_local_base_freq", None)
    assert map_config(cfg).position_table_bytes == 288 * MIB


def test_longrope_keeps_a_table_for_each_of_its_two_windows():
    cfg = {"rope_scaling": {"type": "longrope"}, "original_max_position_embeddings": 4096,
           "partial_rotary_factor": 0.75}
    assert rotary.table_bytes(cfg, 131072, {("full", 128)}) == (131072 + 4096) * 96 * 2


@pytest.mark.parametrize("window", [-10**9, 0, None, "many", [8192], float("nan"), float("inf"), True])
def test_a_window_nobody_can_read_is_assumed_and_said(window):
    cfg = copy.deepcopy(raw("llama-3.3-70b"))
    cfg["max_position_embeddings"] = window
    m = map_config(cfg)
    assert m.position_table_bytes == 131072 * 128 * 2
    assert [w for w in m.warnings if "states no context window" in w]


@pytest.mark.parametrize("over", [
    {"max_position_embeddings": 10**400}, {"max_position_embeddings": 1e30},
    {"rope_scaling": {"rope_type": "linear", "factor": 1e300}},
    {"rope_scaling": {"rope_type": "yarn", "factor": -4}}, {"rope_parameters": [1, 2]},
])
def test_an_absurd_config_is_sized_without_overflowing(over):
    size = map_config({**raw("llama-3.3-70b"), **over}).position_table_bytes
    assert 0 < size <= rotary.MAX_ROWS * 128 * 2


@pytest.mark.parametrize("width", [-10**6, 0, "wide"])
def test_a_width_nobody_can_read_is_four_times_the_hidden_size(width):
    m = map_config({**raw("llama-3.3-70b"), "intermediate_size": width})
    assert m.intermediate_size == 4 * m.hidden_size


def test_a_negative_head_width_is_not_read():
    """It priced the cache below zero, and the gate approved on the difference."""
    cfg = raw("llama-3.3-70b")
    assert map_config({**cfg, "head_dim": -128}).cache_layout == map_config(cfg).cache_layout


@pytest.mark.parametrize("key", ["hidden_size", "num_hidden_layers", "num_attention_heads"])
def test_a_negative_size_is_a_missing_one(key):
    """-1,000,000 layers priced the cache at -31,203 GiB, and it was approved."""
    with pytest.raises(KeyError, match="missing required field"):
        map_config({**raw("llama-3.3-70b"), key: -1_000_000})


@pytest.mark.parametrize("over", [
    {"max_position_embeddings": 10**400, "rope_scaling": {"rope_type": "linear", "factor": 8.0}},
    {"rope_scaling": {"rope_type": "yarn", "factor": 8.0, "original_max_position_embeddings": 10**400}},
    {"head_dim": 10**400},
])
def test_a_number_too_large_for_a_float_is_still_sized(over):
    assert map_config({**raw("llama-3.3-70b"), **over}).position_table_bytes > 0


def test_gemma3_gets_the_head_sizes_its_config_leaves_out():
    """Published quants drop every value equal to the class's default: the 12B's
    heads were read as 240 wide, and the 4B was sized off its image tower."""
    cfg = raw("gemma-3-27b")
    text = {k: v for k, v in cfg.get("text_config", cfg).items()
            if k not in ("head_dim", "num_attention_heads", "num_key_value_heads", "model_type")}
    tower = {"num_hidden_layers": 27, "hidden_size": 1152, "num_attention_heads": 16}
    m = map_config({"model_type": "gemma3", "vision_config": tower,
                    "text_config": {**text, "num_hidden_layers": 34, "hidden_size": 2560}})
    assert (m.num_layers, m.num_attention_heads, m.num_kv_heads, m.head_dim) == (34, 8, 4, 256)


@pytest.mark.parametrize("model_type, said, field, want", [
    ("jetmoe", {"kv_channels": 256}, "head_dim", 256),
    ("qwen3", {"n_heads": 32}, "num_attention_heads", 32),
    ("llama4_text", {"num_kv_heads": 4}, "num_kv_heads", 4),
])
def test_a_size_stated_under_another_name_is_not_a_missing_one(model_type, said, field, want):
    m = map_config({"model_type": model_type, "num_hidden_layers": 2, "hidden_size": 4096, "vocab_size": 9, **said})
    assert getattr(m, field) == want


@pytest.mark.parametrize("config", [
    {"model_type": "nemotron_h", "rope_theta": 10000.0},
    {"model_type": "granitemoehybrid", "rope_theta": 10000.0, "position_embedding_type": "nope"},
])
def test_a_model_that_rotates_nothing_has_no_table_and_no_yarn(config):
    m = map_config({"num_hidden_layers": 2, "hidden_size": 64, "num_attention_heads": 2, "vocab_size": 9, **config})
    assert (m.position_table_bytes, m.rope_theta) == (0, 0)


def test_yarn_is_not_given_a_theta_from_outside_the_model():
    inner = {"num_hidden_layers": 2, "hidden_size": 64, "num_attention_heads": 2, "rope_theta": 500000.0}
    assert map_config({"rope_theta": 10000.0, "vocab_size": 9, "language_config": inner}).rope_theta == 0


def test_an_image_tower_is_never_the_model():
    tower = {"num_hidden_layers": 27, "hidden_size": 1152, "num_attention_heads": 16}
    with pytest.raises(KeyError, match="missing required field"):
        map_config({"model_type": "unknown", "vision_config": tower, "text_config": {"vocab_size": 9}})


@pytest.mark.parametrize("name, theta", [
    ("minicpm5-2b", 5_000_000),
    ("qwen3-next-80b-nvfp4", 0),  # a quarter of the head: the override would drop that
    ("gemma-4-31b-it", 0),  # nested, and set per layer
    ("qwen2.5-vl-7b", 0),  # a video's sections
])
def test_yarn_gets_a_theta_only_where_its_override_holds(name, theta):
    assert map_config(raw(name)).rope_theta == theta


@pytest.mark.parametrize("extra, mib", [
    ({"general.architecture": "gemma3", "rope.scaling.type": "linear", "rope.scaling.factor": 8.0}, 288),
    ({"general.architecture": "qwen3vl", "rope.dimension_sections": [24, 20, 20, 0]}, 128),
])
def test_a_header_gives_the_tables_its_family_builds(extra, mib):
    groups = (("full", 10, 16, 128, 0, 0), ("window", 52, 16, 128, 1024, 0))
    assert rotary.from_gguf({"context_length": 131072, **extra}, groups) == mib * MIB


def test_a_gguf_whose_base_was_not_read_is_sized_off_its_header():
    header = {"context_length": 131072, "rope.scaling.type": "linear", "rope.scaling.factor": 8.0}
    groups = (("full", 10, 16, 128, 0, 0), ("state", 3, 0, 0, 0, 64))
    assert rotary.from_gguf(header, groups) == 8 * 131072 * 128 * 2
    assert rotary.from_gguf({}, None) == 0


def test_both_sizes_reach_the_shape_from_a_config_and_from_a_ggufs_base():
    m = mapped("gemma-4-31b-it")
    shape = _shape_from("m", m, reconcile(m, analytic_breakdown(m), None), "bf16")
    assert (shape.position_table_bytes, shape.intermediate_size) == (384 * MIB, 21504)

    class Client:
        def config(self, _repo):
            return raw("gemma-4-31b-it")

    bare = shape_of("gemma-4-31b-it", position_table_bytes=0, intermediate_size=0)
    based = with_base_layout(Client(), bare, "google/gemma-4-31B-it")
    assert (based.position_table_bytes, based.intermediate_size) == (384 * MIB, 21504)


@pytest.mark.parametrize("theta, kept", [(1e6, 1e6), (1e16, 0), (1e300, 0), (1e-7, 0)])
def test_a_theta_the_launch_could_not_write_is_not_offered(theta, kept):
    """json writes 1e+16, which the launcher refuses after the plan passed."""
    config = {"model_type": "llama", "num_hidden_layers": 2, "hidden_size": 64, "num_attention_heads": 2,
              "vocab_size": 9, "rope_theta": theta}
    assert map_config(config).rope_theta == kept


@pytest.mark.parametrize("key", ["model_max_length", "max_sequence_length", "max_seq_length", "seq_len"])
def test_every_name_vllm_reads_the_context_window_from_is_read(key):
    """Inkling 2 states `model_max_length: 1048576` and nothing else, and the
    plan said "the config states no context window"."""
    m = map_config({"model_type": "llama", "num_hidden_layers": 2, "hidden_size": 64,
                    "num_attention_heads": 4, "vocab_size": 100, "intermediate_size": 128, key: 65536})
    assert m.max_position_embeddings == 65536
    assert not [w for w in m.warnings if "states no context window" in w]
