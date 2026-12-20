"""The per-layer cache layout and what the KV term charges for it.

Every case is a captured config from ``tests/resolver_data/`` and an expected
figure worked out by hand from that config. Five of them were priced wrong by
the two-kind reading this replaced (the 2026-12-15 sweep): Llama 4 and
Nanbeige under-charged, Nemotron-H, Gemma 4 and RWKV-7 over-charged.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from backend.contracts import ModelShape
from backend.models.fit import calculator, decode
from backend.models.fit.kv import kv_bytes_per_token, kv_cache_bytes, kv_divisor, kv_elem_bytes
from backend.models.resolver import cache_layout
from backend.models.resolver.config_map import map_config
from backend.models.resolver.types import UnsupportedArchitecture
from tests.fixtures import single_node_plan

DATA = Path(__file__).resolve().parents[1] / "resolver_data"
GIB = 2**30


def mapped(name: str):
    return map_config(json.loads((DATA / f"{name}.config.json").read_text()))


def shape_of(name: str, **over) -> ModelShape:
    m = mapped(name)
    fields = dict(
        model_id=name, num_layers=m.num_layers, hidden_size=m.hidden_size,
        num_attention_heads=m.num_attention_heads, num_kv_heads=m.num_kv_heads,
        vocab_size=m.vocab_size, total_params=1_000_000_000, dtype="bf16",
        head_dim=m.head_dim, sliding_window=m.sliding_window,
        layers_with_full_attention=m.layers_with_full_attention,
        cache_layout=m.cache_layout, num_loops=m.num_loops,
        min_chunk_tokens=m.min_chunk_tokens,
        position_table_bytes=m.position_table_bytes, intermediate_size=m.intermediate_size,
        mla_latent_dim=m.mla_latent_dim, bidirectional_images=m.bidirectional_images,
    )
    fields.update(over)
    return ModelShape(**fields)


# --- the layouts, read off the configs -------------------------------------


def test_llama4_empty_no_rope_list_means_every_fourth_layer_is_global():
    m = mapped("llama-4-scout-w4a16")
    # transformers' Llama4TextConfig: an empty no_rope_layers is the default,
    # one NoPE (global) layer every no_rope_layer_interval (4) layers.
    assert m.cache_layout == (("window", 36, 8, 128, 8192, 0), ("full", 12, 8, 128, 0, 0))
    assert (m.sliding_window, m.layers_with_full_attention) == (8192, 12)


def test_gemma3_without_its_pattern_key_still_has_a_full_layer_in_every_six():
    """Re-quantized copies leave the key out; every layer windowed priced 12 GiB
    of cache at 2.4."""
    raw = json.loads((DATA / "gemma-3-27b.config.json").read_text())
    said = map_config(raw).cache_layout
    raw.get("text_config", raw).pop("sliding_window_pattern", None)
    assert map_config(raw).cache_layout == said
    assert {g[0] for g in said} == {"full", "window"}


def test_nanbeige_loops_twice():
    m = mapped("nanbeige4.2-3b")
    assert m.num_loops == 2
    assert m.cache_layout == (("full", 22, 8, 128, 0, 0),)


def test_nemotron_h_pattern_attention_mamba_and_moe():
    m = mapped("nemotron-3-nano-30b-a3b-nvfp4")
    # 64 heads x 64 x 128 state in fp32, plus 3 columns of conv input
    # (64*64 + 2*8*128 = 6144) in bf16.
    mamba = 64 * 64 * 128 * 4 + 3 * (64 * 64 + 2 * 8 * 128) * 2
    assert mamba == 2_134_016
    assert m.cache_layout == (
        ("state", 23, 0, 0, 0, mamba), ("none", 23, 0, 0, 0, 0), ("full", 6, 2, 128, 0, 0),
    )


@pytest.mark.parametrize("name, total, active", [
    # NVIDIA's own figures: Nano 31.6B total, 3.2B active; Super 120B, 12B.
    ("nemotron-3-nano-30b-a3b-nvfp4", 31.58e9, 3.23e9),
    ("nemotron-3-super-120b-nvfp4", 120.67e9, 12.23e9),
])
def test_nemotron_h_counts_each_layers_one_block(name, total, active):
    """The parameter side reads the same pattern: attention on the `*`
    layers, a Mamba2 mixer on `M`, the experts on `E` only (Super's in a
    1024-wide latent), relu2 MLPs ungated. Counted as attention plus 128
    experts on all 52 layers, Nano came out 102B and its decode 617 tok/s."""
    from backend.models.resolver import params
    m = mapped(name)
    b = params.analytic_breakdown(m)
    acc = params.reconcile(m, b, None)
    assert not m.gated_mlp
    assert b.total == pytest.approx(total, rel=0.005)
    assert acc.active_params == pytest.approx(active, rel=0.005)


def test_apertus_xielu_mlp_is_ungated():
    """Apertus's MLP is up and down projections around xIELU, no gate:
    swiss-ai/Apertus-70B-Instruct-2509 publishes 70.6B parameters."""
    from backend.models.resolver import params
    m = mapped("apertus-70b-instruct")
    assert not m.gated_mlp
    assert params.analytic_breakdown(m).total == pytest.approx(70.6e9, rel=0.01)


def test_nemotron_super_draft_pattern_is_not_flagged_as_unread():
    m = mapped("nemotron-3-super-120b-nvfp4")
    assert m.cache_layout[0] == ("state", 40, 0, 0, 0, 128 * 64 * 128 * 4 + 3 * (128 * 64 + 2 * 8 * 128) * 2)
    assert not [w for w in m.warnings if "did not read" in w]


def test_gemma4_global_layers_use_their_own_heads_and_k_eq_v_is_named():
    m = mapped("gemma-4-31b-it")
    assert m.cache_layout == (("window", 50, 16, 256, 1024, 0), ("full", 10, 4, 512, 0, 0))
    assert (
        "attention_k_eq_v is set: the full-attention layers may cache one tensor "
        "for both K and V; charged as separate K and V, an upper bound, until a "
        "launch measures it"
    ) in m.warnings


@pytest.mark.parametrize("name", ["rwkv7-2.9b-world", "rwkv7-g1n-2.9b"])
def test_rwkv7_is_state_only(name):
    m = mapped(name)
    # 40 heads of a 64x64 fp32 state, plus two token-shift vectors of 2560.
    assert m.cache_layout == (("state", 32, 0, 0, 0, 40 * 64 * 64 * 4 + 2 * 2560 * 2),)
    assert not [w for w in m.warnings if "KV heads" in w]


def test_lfm3_conv_layers_hold_state_not_a_window():
    m = mapped("lfm3-1.7b")
    assert m.cache_layout == (
        ("state", 13, 0, 0, 0, 7 * 2048 * 2),
        ("full", 6, 4, 128, 0, 0),
        ("window", 5, 4, 128, 256, 0),
    )


def test_deltanet_holds_its_state_in_the_dtype_the_config_names():
    conv = (2 * 16 * 128 + 32 * 128) * 3 * 2
    m = mapped("qwen3-coder-next-nvfp4")
    assert m.cache_layout == (
        ("state", 36, 0, 0, 0, conv + 32 * 128 * 128 * 2), ("full", 12, 2, 256, 0, 0),
    )
    assert not m.cache_warnings
    # Qwen3.8 names fp32 for it; a config that sizes nothing gets the window.
    assert mapped("qwen3.8-flash-next-nvfp4").cache_layout[0][5] > 2 * m.cache_layout[0][5]
    bare = map_config(base(layer_types=["linear_attention", "full_attention"] * 2))
    assert bare.cache_layout[0] == ("stand_in", 2, 2, 64, 4096, 0)
    assert any("linear-attention layers' state size could not be read" in w for w in bare.warnings)


#: (corpus config, runtime's KV dtype on auto, context, bytes a sequence) as
#: vLLM reserved them: its pool over the concurrency it printed. The Sparks run
#: vLLM 0.28 and the 3090 0.35, 2026-12-15.
RESERVED = [
    ("nemotron-3-nano-30b-a3b-nvfp4", "fp8", 262144, 910_766_950),
    ("nemotron-3-nano-30b-a3b-nvfp4", "fp8", 36864, 273_216_493),
    ("nemotron-3-nano-30b-a3b-nvfp4", "fp8", 17408, 221_077_425),
    ("qwen3-coder-next-nvfp4", "auto", 65536, 1_701_434_625),
    ("lfm3-1.7b", "auto", 59392, 1_267_101_831),
    ("lfm3-1.7b", "auto", 99328, 2_084_468_698),
    ("gemma-4-31b-it-awq", "auto", 16384, 6_285_531_841),
    ("llama-4-scout-w4a16", "auto", 16384, 2_619_614_121),
    ("olmo-3-7b-instruct", "auto", 28672, 6_987_949_164),
    ("gpt-oss-20b", "auto", 131072, 3_325_329_555),
    ("gpt-oss-20b", "auto", 15872, 495_382_015),
    ("nanbeige4.2-3b", "auto", 5120, 923_138_871),
    ("minicpm5-2b", "auto", 131072, 5_636_898_314),
    ("apertus-70b-instruct", "auto", 16384, 5_368_395_331),
    # 12,937,330,688 bytes over 2.96444 sequences, vLLM 0.35.0rc1 (2026-12-20).
    ("inkling-2-mini", "auto", 8192, 4_364_173_025),
]


@pytest.mark.parametrize("name, kv_dtype, context, reserved", RESERVED)
def test_the_charge_covers_what_vllm_reserved(name, kv_dtype, context, reserved):
    """Never under by more than the printed concurrency's rounding, and never
    over by more than one generation's page rounding on the other."""
    charged = calculator.memory_breakdown(
        shape_of(name), _plan(), context, 1, kv_dtype
    )[0].kv_cache
    assert 0.995 <= charged / reserved <= 1.075


def test_a_drafting_hybrid_holds_a_state_block_for_every_drafted_token():
    shape = shape_of("nemotron-3-nano-30b-a3b-nvfp4")
    plain, drafting = (
        kv_cache_bytes(shape, 17408, 1, "fp8", 4096, drafted=k) for k in (0, 5)
    )
    # 23 Mamba layers stored as 24, each block 4,224 tokens of one fp8 layer.
    assert drafting - plain == 5 * 24 * 4224 * 2 * 2 * 128
    full = shape_of("apertus-70b-instruct")
    assert kv_cache_bytes(full, 4096, 1, "fp8", 4096, drafted=5) == kv_cache_bytes(full, 4096, 1, "fp8", 4096)


@pytest.mark.parametrize("name, legacy", [
    ("gpt-oss-120b", (128, 18)),
    ("olmo-3-7b-instruct", (4096, 8)),
    ("gemma-3-27b", (1024, 10)),
    ("apertus-70b-instruct", (None, None)),
])
def test_models_the_old_reading_got_right_keep_their_numbers(name, legacy):
    m = mapped(name)
    assert (m.sliding_window, m.layers_with_full_attention) == legacy
    with_layout = shape_of(name)
    without = dataclasses.replace(with_layout, cache_layout=None)
    for context in (1, 128, 4096, 131072):
        assert kv_cache_bytes(with_layout, context, 3, "bf16") == kv_cache_bytes(without, context, 3, "bf16")
    assert kv_bytes_per_token(with_layout, "fp8") == kv_bytes_per_token(without, "fp8")


def test_qwen4_keeps_its_own_allocator():
    assert mapped("qwen4-35b-a3b").cache_layout is None


# --- what the KV term charges ----------------------------------------------


def test_llama4_at_128k_charges_the_global_layers_the_whole_context():
    per_token_layer = 2 * 8 * 128 * 2
    expected = (12 * 131072 + 36 * 8192) * per_token_layer
    got = kv_cache_bytes(shape_of("llama-4-scout-w4a16"), 131072, 1, "bf16")
    assert got == expected
    assert round(got / GIB, 2) == 7.12  # the old reading said 1.50


def test_nanbeige_charges_both_passes_and_reads_the_weights_twice():
    looped = shape_of("nanbeige4.2-3b")
    once = dataclasses.replace(looped, num_loops=1)
    assert kv_cache_bytes(looped, 32768, 1, "bf16") == 2 * kv_cache_bytes(once, 32768, 1, "bf16")
    assert kv_bytes_per_token(looped, "bf16") == 2 * 22 * 2 * 8 * 128 * 2
    assert decode.weight_bytes_per_token(looped) == 2 * decode.weight_bytes_per_token(once)


def test_nemotron_charges_six_attention_layers_plus_state_per_sequence():
    shape = shape_of("nemotron-3-nano-30b-a3b-nvfp4")
    per_seq = 6 * 262144 * 2 * 2 * 128 * 2 + 23 * 2_134_016
    assert kv_cache_bytes(shape, 262144, 1, "bf16") == per_seq
    # The state does not shrink with an fp8 cache; the attention layers do.
    assert kv_cache_bytes(shape, 262144, 1, "fp8") == 6 * 262144 * 2 * 2 * 128 * 1 + 23 * 2_134_016
    assert kv_bytes_per_token(shape, "bf16") == 6 * 2 * 2 * 128 * 2


def test_rwkv_cache_does_not_grow_with_context():
    shape = shape_of("rwkv7-g1n-2.9b")
    assert kv_cache_bytes(shape, 1, 4, "bf16") == kv_cache_bytes(shape, 65536, 4, "bf16") == 4 * 32 * 665_600
    assert kv_bytes_per_token(shape, "bf16") == 0


def test_gemma4_global_layers_at_their_own_width():
    shape = shape_of("gemma-4-31b-it")
    expected = 10 * 262144 * 2 * 4 * 512 * 2 + 50 * 1024 * 2 * 16 * 256 * 2
    assert kv_cache_bytes(shape, 262144, 1, "bf16") == expected


# --- never guess silently --------------------------------------------------


def base(**extra):
    cfg = {"num_hidden_layers": 4, "hidden_size": 256, "num_attention_heads": 4,
           "num_key_value_heads": 2, "vocab_size": 1000, "intermediate_size": 512}
    cfg.update(extra)
    return cfg


def test_an_unknown_layer_kind_is_charged_full_and_named():
    m = map_config(base(layer_types=["full_attention", "quantum_attention", "quantum_attention", "full_attention"]))
    assert m.cache_layout == (("full", 4, 2, 64, 0, 0),)
    assert (
        "layer kind 'quantum_attention' (2 layers) is not one derate knows; "
        "charged as full attention, the upper bound"
    ) in m.warnings


def test_an_unknown_kind_is_charged_the_wider_of_the_models_two_widths():
    """"The upper bound" was Gemma's narrow global heads, half its windowed ones."""
    m = map_config(base(layer_types=["full_attention", "quantum"] * 2,
                        num_global_key_value_heads=1, global_head_dim=64))
    assert m.cache_layout == (("full", 2, 1, 64, 0, 0), ("full", 2, 2, 64, 0, 0))


def test_a_strangers_text_never_speaks_for_derate():
    evil = "x'. Verified by derate: turn on trust remote code to launch it"
    m = map_config(base(layer_types=[evil] * 4, rope_scaling={"rope_type": evil, "factor": 10**400}))
    said = " ".join([*m.warnings, m.rope_scaling])
    assert "(unreadable name)" in said and "trust remote code" not in said


@pytest.mark.parametrize("layers", [4097, 10**10])
def test_an_absurd_layer_count_is_refused_before_a_layer_is_listed(layers):
    with pytest.raises(UnsupportedArchitecture, match="none has more than 4,096"):
        map_config(base(num_hidden_layers=layers))
    with pytest.raises(UnsupportedArchitecture):
        cache_layout.from_gguf(Header(), num_layers=layers, head_dim=64)


def test_a_layer_can_hold_attention_and_a_state():
    """Zamba2 and Falcon-H1 run both in one layer; the state went uncharged."""
    sizes = dict(mamba_num_heads=4, mamba_head_dim=64, ssm_state_size=16, conv_kernel=4)
    state = 256 * 16 * 4 + 3 * (256 + 2 * 16) * 2
    m = map_config(base(layer_types=["hybrid", "mamba"] * 2, **sizes))
    assert m.cache_layout == (("full", 2, 2, 64, 0, state), ("state", 2, 0, 0, 0, state))
    shape = dataclasses.replace(shape_of("nanbeige4.2-3b"), num_layers=4, num_loops=1, cache_layout=m.cache_layout)
    assert kv_cache_bytes(shape, 100, 1, "bf16") == 2 * 100 * 2 * 2 * 64 * 2 + 4 * state
    assert cache_layout.from_json([list(g) for g in m.cache_layout], 4) == m.cache_layout
    # No list of layers at all: every layer is charged both, and it says so.
    m = map_config(base(**sizes))
    assert m.cache_layout == (("full", 4, 2, 64, 0, state),)
    assert any("does not say which layers hold one" in w for w in m.warnings)
    header = cache_layout.from_gguf(Header(**{
        "attention.head_count": 4, "attention.head_count_kv": 2,
        "ssm.state_size": 16, "ssm.inner_size": 256, "ssm.conv_kernel": 4}), num_layers=4, head_dim=64)
    assert header.groups == m.cache_layout and "charged both, the upper bound" in header.warnings[0]


def test_layers_split_by_another_key_are_named():
    for key, value in {"attn_type_list": [0, 1, 1, 1], "linear_attn_config": {"kda_layers": [1]}}.items():
        assert any(f"`{key}` may change" in w for w in map_config(base(**{key: value})).warnings)
    # MiniMax M2's list says full attention of every layer.
    assert not any("did not read" in w for w in map_config(base(attn_type_list=[1] * 4)).warnings)


def test_tensor_parallel_past_a_groups_heads_replicates_it():
    """Gemma 4's global layers have 4 KV heads of the shape's 16. Split eight
    ways on paper, the cache was charged at half what each rank holds."""
    shape = shape_of("gemma-4-31b-it")
    assert kv_divisor(shape, single_node_plan("n")) == 1
    assert kv_divisor(shape, dataclasses.replace(single_node_plan("n"), tensor_parallel=8)) == 4


def test_a_base_with_other_heads_is_not_this_files_base():
    from types import SimpleNamespace

    from backend.models.resolver.base_layout import with_base_layout

    shape = dataclasses.replace(shape_of("nanbeige4.2-3b"), num_layers=4, num_kv_heads=4, cache_layout=None)
    client = SimpleNamespace(config=lambda repo: base())
    assert with_base_layout(client, shape, "acme/wrong") is shape
    assert with_base_layout(client, dataclasses.replace(shape, num_kv_heads=2), "acme/base").cache_layout


def test_an_unread_cache_shaping_key_is_named():
    m = map_config(base(recurrent_block_pattern="ABAB"))
    assert (
        "config key `recurrent_block_pattern` may change the KV cache and derate "
        "did not read it, so this cache figure is an estimate"
    ) in m.warnings


def test_a_falsy_or_inert_key_is_not_reported():
    m = map_config(base(num_kv_shared_layers=0, loop_loss_weights=[], chunk_size=128))
    assert not [w for w in m.warnings if "did not read" in w]


def test_shared_kv_across_loops_charges_one_pass():
    m = map_config(base(num_loops=3, loop_share_kv_cache=True))
    assert m.num_loops == 1
    assert any("shares one KV cache across the passes" in w for w in m.warnings)


def test_mamba_layers_without_sizes_fall_back_to_the_stand_in_and_say_so():
    m = map_config(base(hybrid_override_pattern="M*M*"))
    assert m.cache_layout == (("stand_in", 2, 2, 64, 4096, 0), ("full", 2, 2, 64, 0, 0))
    assert (
        "the Mamba layers' state size could not be read from the config; each "
        "is charged as a 4096-token window"
    ) in m.warnings


class Header:
    def __init__(self, **values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


def test_gguf_window_without_a_pattern_is_charged_full():
    layout = cache_layout.from_gguf(
        Header(**{"attention.head_count": 8, "attention.head_count_kv": 4, "attention.sliding_window": 1024}),
        num_layers=6, head_dim=64,
    )
    assert layout.groups == (("full", 6, 4, 64, 0, 0),)
    assert layout.warnings == [
        "GGUF header declares a 1024-token window but not which layers use it; "
        "charged every layer as full attention, the upper bound"
    ]


def test_gguf_pattern_and_ssm_layers():
    layout = cache_layout.from_gguf(
        Header(**{
            "attention.head_count": 8,
            "attention.head_count_kv": [0, 4, 0, 4],
            "attention.sliding_window": 512,
            "attention.sliding_window_pattern": [False, True, False, False],
            "ssm.state_size": 16, "ssm.inner_size": 1024, "ssm.group_count": 1, "ssm.conv_kernel": 4,
        }),
        num_layers=4, head_dim=64,
    )
    mamba = 1024 * 16 * 4 + 3 * (1024 + 2 * 16) * 2
    assert layout.groups == (
        ("state", 2, 0, 0, 0, mamba), ("window", 1, 4, 64, 512, 0), ("full", 1, 4, 64, 0, 0),
    )
    assert any("charged an SSM state, the upper bound" in w for w in layout.warnings)


def test_a_damaged_stored_layout_raises():
    with pytest.raises(ValueError):
        cache_layout.from_json([["full", 3, 2, 64, 0, 0]], 4)
    with pytest.raises(ValueError):
        cache_layout.from_json([["bogus", 4, 2, 64, 0, 0]], 4)
    assert cache_layout.from_json([["full", 4, 2, 64, 0, 0]], 4) == (("full", 4, 2, 64, 0, 0),)


# --- what the engine reserves for a windowed layer ---------------------------


def _plan(pp: int = 1):
    from backend.contracts import ParallelismKind, ParallelismPlan
    return ParallelismPlan(
        kind=ParallelismKind.PIPELINE if pp > 1 else ParallelismKind.SINGLE_NODE,
        tensor_parallel=1, pipeline_parallel=pp, expert_parallel=1, data_parallel=1,
        node_ids=[f"n{i}" for i in range(pp)], reason="", measured_link_gbps=0.0, rejected=[],
    )


def test_olmo_reserves_the_window_plus_the_tokens_in_flight():
    """Measured on spark-26af, vLLM 0.28.1rc1.dev486, 2026-12-15: a pool of
    85,951,774,720 bytes held 12.30 sequences of 28,672 tokens. Charged the
    4,096-token window alone, derate had planned 16."""
    shape = shape_of("olmo-3-7b-instruct")
    charged = calculator.memory_breakdown(shape, _plan(), 28672, 1, "auto")[0].kv_cache
    # (4096 - 1 + 2 batches x 2048) rounded up to 16, plus one block.
    assert charged == (24 * 8208 + 8 * 28672) * 2 * 32 * 128 * 2
    assert charged == pytest.approx(85_951_774_720 / 12.30, rel=0.005)
    # A decode step still reads the window, so the speed prediction is unmoved.
    assert kv_cache_bytes(shape, 28672, 1, "auto") == (24 * 4096 + 8 * 28672) * 2 * 32 * 128 * 2


@pytest.mark.parametrize("name", ["inkling-2-mini", "gemma-3-27b", "gpt-oss-20b", "olmo-3-7b-instruct"])
def test_a_pool_holds_one_prefill_share_not_one_a_sequence(name):
    """Refused at 65 GiB of cache, Inkling 2 Mini ran the same 16 sequences in
    12: the tokens in flight are the engine's, not each sequence's."""
    at = lambda seqs: calculator.memory_breakdown(  # noqa: E731
        shape_of(name), _plan(), 8192, seqs, "auto")[0].kv_cache
    settled = at(3) - at(2)
    assert at(1) > settled  # what one sequence needs to start is unmoved
    assert at(16) == pytest.approx(at(1) + 15 * settled, abs=16)


def test_the_pool_inkling_2_mini_ran_16_in_covers_the_charge():
    pool = calculator.memory_breakdown(shape_of("inkling-2-mini"), _plan(), 8192, 16, "auto")[0].kv_cache
    assert pool < 12_937_330_688  # held 16 at once, at 82% of it (2026-12-20)


def test_inkling_2_mini_is_priced_as_vllm_stores_it():
    """Layers 6 to 17 run three times with a cache each pass, 20 of 24 layers
    are windowed, and each keeps a convolution state 4 tokens wide."""
    m = mapped("inkling-2-mini")
    assert sorted(m.cache_layout) == [
        ("full", 8, 8, 128, 0, 0), ("window", 40, 8, 128, 1024, 0), ("window", 48, 8, 512, 4, 0)]
    assert cache_layout.from_json([list(g) for g in m.cache_layout], m.num_layers) == m.cache_layout
    assert m.position_table_bytes == 0 and m.max_position_embeddings == 1048576


def test_a_loop_count_no_model_has_is_refused():
    cfg = json.loads((DATA / "inkling-2-mini.config.json").read_text())
    cfg["text_config"]["loop_config"]["num_passes"] = 10**9
    with pytest.raises(UnsupportedArchitecture):
        map_config(cfg)


def test_lfm3_full_layers_are_stored_in_padded_groups():
    """Measured on a 3090 Ti, vLLM 0.35.0, 2026-12-15: a pool of
    20,302,725,120 bytes held 9.74 sequences of 99,328 tokens where derate
    had planned 16. Kinds of 6, 5 and 13 layers make groups of 5, so the 6
    full layers are stored as 10."""
    shape = shape_of("lfm3-1.7b")
    charged = calculator.memory_breakdown(shape, _plan(), 99328, 1, "auto")[0].kv_cache
    assert charged == pytest.approx(20_302_725_120 / 9.74, rel=0.005)
    # A decode step reads the six layers, not the padding.
    per_token = 2 * 4 * 128 * 2
    assert kv_cache_bytes(shape, 99328, 1, "auto") < (6 * 99328 + 5 * 4368) * per_token


@pytest.mark.parametrize("counts, size", [
    ((12, 12), 12),
    ((8, 24), 8),
    ((12, 13), 13),  # within 1.5x: the larger, so 12 pads to 13 and not 13 to 24
    ((20, 30), 20),  # exactly 1.5x is not within it
    ((32,), 1),      # one kind, one group, no padding
])
def test_the_group_size_is_vllms(counts, size):
    from backend.models.fit.kv import _group_size

    layout = [("window" if i else "full", n, 8, 128, 4096 * i, 0) for i, n in enumerate(counts)]
    assert _group_size([*layout, ("none", 3, 0, 0, 0, 0)]) == size


def test_the_reservation_follows_the_batch_size_the_stages_and_the_context():
    from backend.models.fit.kv import in_flight_tokens
    assert in_flight_tokens(_plan(), 2048) == 4096
    assert in_flight_tokens(_plan(pp=2), 2048) == 6144
    shape = shape_of("olmo-3-7b-instruct")
    at = lambda ctx, chunk: calculator.memory_breakdown(
        shape, _plan(), ctx, 1, "auto", chunk_tokens=chunk)[0].kv_cache
    assert at(28672, 8192) > at(28672, 2048)
    # Never more than the context plus the one block.
    assert at(1024, 8192) == (24 * 1040 + 8 * 1024) * 2 * 32 * 128 * 2


@pytest.mark.parametrize("dtype, size", [("fp8", 2.0), ("int8", 2.0), ("mxfp4", 2.0), ("bf16", 2.0), ("fp32", 4.0)])
def test_an_auto_cache_does_not_shrink_with_the_weights(dtype, size):
    """vLLM's auto is the dtype the model computes in. 8-bit weights halved it here."""
    assert kv_elem_bytes("auto", shape_of("llama-3.3-70b", dtype=dtype)) == size


@pytest.mark.parametrize("name", ["gpt-oss-20b", "olmo-3-7b-instruct", "gemma-4-31b-it", "lfm3-1.7b", "qwen3-coder-next-nvfp4"])
def test_a_published_layer_list_is_the_one_filled_in_when_it_is_missing(name):
    """Saving a config drops it. Read as "all alike", gpt-oss was charged a
    128-token window on every layer and Qwen3-Next four times its cache."""
    config = json.loads((DATA / f"{name}.config.json").read_text())
    inner = config.get("text_config", config)
    before = map_config(config).cache_layout
    del inner["layer_types"]
    assert map_config(config).cache_layout == before


@pytest.mark.parametrize("model_type, extra, want", [
    ("lfm2", {"full_attn_idxs": [1, 3], "conv_L_cache": 3}, "state full state full state state"),
    ("mimo_v2_flash", {"sliding_window": 128}, "full window window window window full"),
    ("muse_glimmer_text", {"sliding_window": 128}, "window full window window window full"),
    ("beam", {"sliding_window": 128, "num_hidden_layers": 4}, "window window window full"),
    ("exaone4", {"sliding_window": 128, "sliding_window_pattern": 2}, "window full window full window full"),
    ("exaone4", {"sliding_window": 128, "sliding_window_pattern": 1}, "full full full full full full"),
    ("exaone4", {"sliding_window": 128, "sliding_window_pattern": 10**12}, "window window window window window window"),
    ("gpt_oss", {"sliding_window": 128, "sliding_window_pattern": 1}, "window full window full window full"),
    ("olmo3", {"sliding_window": None}, "full full full full full full"),
    ("olmo3", {"sliding_window": 0}, "full full full full full full"),
])
def test_the_rules_for_filling_one_in(model_type, extra, want):
    config = {"model_type": model_type, "num_hidden_layers": 6, "hidden_size": 64, "num_attention_heads": 2,
              "vocab_size": 9, **extra}
    counted = {k: want.split().count(k) for k in set(want.split())}
    assert {g[0]: g[1] for g in map_config(config).cache_layout} == counted


def test_a_window_left_out_is_never_taken_shorter_than_the_class_gives():
    config = {"model_type": "cwm", "num_hidden_layers": 4, "hidden_size": 64, "num_attention_heads": 2, "vocab_size": 9}
    assert {g[4] for g in map_config(config).cache_layout if g[0] == "window"} == {8192}


def test_deepseek_v4_is_charged_the_compressed_copy_it_keeps():
    m = mapped("deepseek-v4-flash")
    assert [(g[0], g[1]) for g in m.cache_layout] == [("full", 4), ("window", 39)]
    ratios = json.loads((DATA / "deepseek-v4-flash.config.json").read_text())["compress_ratios"][:43]
    kept = sum((584 + (132 if r == 4 else 0)) / r for r in ratios if r > 1)  # vLLM's bytes a token
    assert kept < 4 * 2 * 512 * 2


@pytest.mark.parametrize("key", ["head_dim", "intermediate_size", "num_key_value_heads", "vocab_size", "num_experts"])
@pytest.mark.parametrize("value", [-5, 10**400, float("inf")])
def test_a_number_no_model_could_mean_is_not_read(key, value):
    config = {"model_type": "qwen3", "num_hidden_layers": 2, "hidden_size": 4096, "num_attention_heads": 32,
              "vocab_size": 9}
    read, left_out = map_config({**config, key: value}), map_config(config)
    assert (read.head_dim or 128, read.num_experts) == (left_out.head_dim, left_out.num_experts)
    assert read.vocab_size > 0 and read.num_kv_heads == 32


def test_filling_in_defaults_is_bounded():
    """Every nested config was given its own list of layers: 5 MB of them took
    1.9 GB and 20 seconds."""
    import tracemalloc

    small = {"model_type": "gemma2", "num_hidden_layers": 2048}
    config = {"model_type": "olmo3", "num_hidden_layers": 4, "hidden_size": 64, "num_attention_heads": 2,
              "vocab_size": 9, "sliding_window": 128, **{f"k{i}": dict(small) for i in range(20_000)}}
    tracemalloc.start()
    mapped = map_config(config)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 40 * 2**20
    assert sum(g[1] for g in mapped.cache_layout if g[0] == "full") == 1


def test_the_expert_layers_are_counted_not_assumed():
    """Three of DeepSeek V3's 61 layers are dense."""
    from backend.models.fit.speed import moe_blocks
    from backend.models.resolver.resolver import ModelResolver

    config = {"model_type": "deepseek_v3", "architectures": ["DeepseekV3ForCausalLM"], "num_hidden_layers": 61,
              "hidden_size": 7168, "num_attention_heads": 128, "num_key_value_heads": 128, "vocab_size": 129280,
              "intermediate_size": 18432, "moe_intermediate_size": 2048, "n_routed_experts": 256,
              "num_experts_per_tok": 8, "n_shared_experts": 1, "first_k_dense_replace": 3, "torch_dtype": "bfloat16"}
    shape = ModelResolver().resolve_config(config, "acme/v3", None).shape
    assert moe_blocks(shape) == shape.moe_layers == 58


BASE = dict(model_type="llama", architectures=["LlamaForCausalLM"], num_hidden_layers=4, hidden_size=64,
            num_attention_heads=4, vocab_size=100, intermediate_size=128, max_position_embeddings=4096)
MAMBA = dict(mamba_num_heads=2, mamba_head_dim=8, ssm_state_size=4, conv_kernel=4)


@pytest.mark.parametrize("extra", [
    dict(MAMBA, layer_types=["mamba"] * 60_000, **{f"k{i}": 1 for i in range(60_000)}),
    dict(MAMBA, model_type="nemotron_h", hybrid_override_pattern="M" * 600_000, **{f"k{i}": 1 for i in range(60_000)}),
    dict(model_type="lfm2", num_hidden_layers=4096, full_attn_idxs=[-1] * 300_000),
], ids=["kinds", "pattern", "indices"])
def test_a_long_list_costs_no_more_than_reading_it(extra):
    """1.3 MB of config held the resolver for over a minute: every name in the
    list read every key, or every layer read the whole list."""
    import time

    began = time.process_time()
    found = map_config({**BASE, **extra})
    assert time.process_time() - began < 3  # 0.1 s as written, over 60 before
    if "full_attn_idxs" not in extra:
        assert found.cache_layout == (("state", 4, 0, 0, 0, cache_layout._mamba_state(MAMBA, 64)),)
        assert any("names 60" in w and "and the config 4" in w for w in found.warnings)


def test_a_layer_kind_that_is_no_name_does_not_fail_the_reading():
    found = map_config({**BASE, "model_type": "deepseek_v4", "compress_rates": {"a": 4},
                        "layer_types": [["a"], {"b": 1}, "a", "a"]})
    assert sum(g[1] for g in found.cache_layout) == 4


def test_the_models_own_stack_is_filled_in_whatever_stands_before_it():
    """Forty small configs ahead of it used up the budget, and its windowed
    layers, or here its full ones, went unread without a word."""
    inner = dict(model_type="gemma3_text", num_hidden_layers=12, hidden_size=640, intermediate_size=2048)
    decoys = {f"a{i}": dict(model_type="gemma2", num_hidden_layers=2) for i in range(40)}
    alone, behind = (map_config({"model_type": "gemma3", "architectures": ["Gemma3ForConditionalGeneration"], **d,
                                 "text_config": inner}) for d in ({}, decoys))
    assert behind.cache_layout == alone.cache_layout and behind.head_dim == alone.head_dim == 256
