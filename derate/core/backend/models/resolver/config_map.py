"""config.json to model shape fields.

Key names vary by architecture and every one of them has been spelled at least
three ways. The rules here are deliberately explicit rather than clever: a
silently wrong ``num_kv_heads`` over-charges or under-charges the KV cache by
the grouped-query ratio, which is 4x or 8x on the models people actually run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Sub-config keys that hold the language model when the top level is a wrapper
# around a multimodal composite (Gemma 3, Llama 4, Llava, Qwen-Omni).
#
# `thinker_config` and `talker_config` are in that order on purpose. A
# Qwen-Omni checkpoint has both: the thinker is the stack that answers
# /v1/chat/completions and the talker is the one that emits speech tokens, so
# the thinker is the shape a served model should be sized by.
#
# This list is not the whole answer and is not meant to be. It is a hand-kept
# list of somebody else's key names, and it failed the way such lists always
# fail -- `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` keeps its stack under
# `talker_config` and was refused outright. `_discover_stacks` below is the
# part that does not need a name.
_TEXT_CONFIG_KEYS = (
    "text_config", "language_config", "llm_config", "decoder",
    "thinker_config", "talker_config",
)

#: How deep `_discover_stacks` looks. Qwen-Omni buries the stack that matters
#: two levels down (`thinker_config.text_config`), so 1 is not enough; 3 is
#: past every composite anyone has published and stops the walk from wandering
#: into `id2label` and `rope_parameters`.
_MAX_STACK_DEPTH = 3
_VISION_CONFIG_KEYS = ("vision_config", "vision_tower_config", "visual", "vit_config")

_LAYER_KEYS = ("num_hidden_layers", "n_layer", "n_layers", "num_layers", "num_blocks")
_HIDDEN_KEYS = ("hidden_size", "d_model", "n_embd", "model_dim", "hidden_dim", "dim")
_HEAD_KEYS = ("num_attention_heads", "n_head", "num_heads", "n_heads", "attention_heads")

# Encoder-decoder speech models (Whisper and its descendants) publish their
# widths per half rather than once. The decoder is the autoregressive half --
# it is what generates tokens and what holds a KV cache -- so it is the half a
# shape must describe. Consulted only when the ordinary keys are absent, so no
# decoder-only config can reach them.
_DECODER_LAYER_KEYS = ("decoder_layers", "n_decoder_layers")
_DECODER_HEAD_KEYS = ("decoder_attention_heads",)
_KV_HEAD_KEYS = (
    "num_key_value_heads",
    "num_kv_heads",
    "n_head_kv",
    "n_kv_heads",
    "num_query_groups",  # Nemotron / Megatron lineage
    "multi_query_group_num",  # ChatGLM
    "attention_kv_heads",
    # gpt-fast's ModelArgs, which the DualAR speech checkpoints inherited from
    # Fish Speech: `n_head` queries against `n_local_heads` key/value heads,
    # sized in the projection as (n_head + 2 * n_local_heads) * head_dim. The
    # name reads like a tensor-parallel shard count and is not one -- no
    # published config states a sharded head count, because the shard is
    # chosen at launch. Without it a 14-head/2-KV-head model was charged as
    # multi-head and its KV cache came out seven times too large.
    "n_local_heads",
)
_VOCAB_KEYS = ("vocab_size", "padded_vocab_size", "n_vocab")
_HEAD_DIM_KEYS = ("head_dim", "attention_head_dim", "kv_channels", "d_head")
_INTERMEDIATE_KEYS = (
    "intermediate_size",
    "ffn_hidden_size",
    "n_inner",
    "d_ff",
    "feed_forward_length",
)
_EXPERT_COUNT_KEYS = (
    "num_local_experts",
    "num_experts",
    "n_routed_experts",
    "moe_num_experts",
    "num_routed_experts",
    "expert_count",
)
_EXPERT_TOPK_KEYS = (
    "num_experts_per_tok",
    "experts_per_token",
    "moe_top_k",
    "moe_k",
    "n_experts_per_tok",
    "expert_used_count",
    "topk",
    # Gemma 4's spelling, DiffusionGemma included. Absent from this list, a
    # config that states `top_k_experts: 8` fell through to the assumed 2 --
    # a four-fold understatement of active parameters, on a model whose own
    # config said the number plainly.
    "top_k_experts",
)
_MOE_INTERMEDIATE_KEYS = (
    "moe_intermediate_size",
    "moe_ffn_hidden_size",
    "expert_intermediate_size",
    "moe_intermediate_dim",
)
_GATED_ACTS = ("silu", "swiglu", "geglu", "swish", "glu")
#: Architectures whose MLP is two matrices, not three.
_NON_GATED_TYPES = (
    "gpt2", "gptj", "gpt_neox", "gpt_bigcode", "bloom", "opt", "falcon",
    "mpt", "codegen", "starcoder", "santacoder", "xglm",
)


def _first(config: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in config and config[key] is not None:
            return config[key]
    return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _int_tuple(value: Any) -> tuple[int, ...]:
    """A config list of integers, with every unreadable entry dropped.

    A string is not treated as a sequence here even though it is iterable:
    ``"40"`` would come back as ``(4, 0)``, which is a layer list nobody wrote.
    """
    if not isinstance(value, (list, tuple)):
        return ()
    out = [_int(item) for item in value]
    return tuple(item for item in out if item is not None)


def _is_stack(config: dict[str, Any]) -> bool:
    """Does this dict describe a transformer stack we can size?

    All three fields, under any spelling the mapper already understands, so a
    sub-config written with ``n_layer``/``n_embd``/``n_head`` is found on the
    same terms as one written the modern way.
    """
    return all(
        _first(config, keys) is not None
        for keys in (_LAYER_KEYS, _HIDDEN_KEYS, _HEAD_KEYS)
    )


def _merged(root: dict[str, Any], sub: dict[str, Any]) -> dict[str, Any]:
    """*sub*, over the root's scalars.

    Some wrappers keep ``vocab_size`` or ``torch_dtype`` outside the stack, so
    the top level stays a fallback -- but only its scalars, or a sibling
    sub-config's fields would leak in and be read as this stack's.
    """
    merged = {k: v for k, v in root.items() if not isinstance(v, dict)}
    merged.update(sub)
    return merged


def _named_stack(config: dict[str, Any]) -> dict[str, Any] | None:
    """The stack under a key we know by name, descending when it wraps again.

    `thinker_config` is why the descent exists: it holds no shape fields
    itself, its own `text_config` does. One level of recursion covers that and
    every other wrapper-around-a-wrapper published so far.
    """
    for key in _TEXT_CONFIG_KEYS:
        sub = config.get(key)
        if not isinstance(sub, dict):
            continue
        if _is_stack(sub):
            return sub
        inner = _named_stack(sub)
        if inner is not None:
            return _merged(sub, inner)
    return None


def _discover_stacks(
    config: dict[str, Any], path: str = "", depth: int = 0
) -> list[tuple[str, dict[str, Any]]]:
    """Every transformer stack in *config*, by dotted path, deepest included.

    The fallback for a wrapper nobody has taught this module about. It is
    reached only where `map_config` used to raise, so it cannot change a model
    that already resolves -- it can only turn a refusal into a shape.
    """
    found: list[tuple[str, dict[str, Any]]] = []
    if depth > _MAX_STACK_DEPTH:
        return found
    for key, sub in config.items():
        if not isinstance(sub, dict) or not sub:
            continue
        here = f"{path}.{key}" if path else key
        if _is_stack(sub):
            found.append((here, sub))
        found.extend(_discover_stacks(sub, here, depth + 1))
    return found


def _stack_size(sub: dict[str, Any]) -> int:
    """Layers times width, the ranking used to pick between stacks.

    Crude on purpose, and it is the number that matters: it is monotonic in
    both of the dimensions that drive KV cache per token, and it is what
    separates a model's own stack from the auxiliary heads bolted beside it.
    """
    layers = _int(_first(sub, _LAYER_KEYS)) or 0
    hidden = _int(_first(sub, _HIDDEN_KEYS)) or 0
    return layers * hidden


def _describe(path: str, sub: dict[str, Any]) -> str:
    layers = _int(_first(sub, _LAYER_KEYS)) or 0
    hidden = _int(_first(sub, _HIDDEN_KEYS)) or 0
    return f"{path!r} ({layers} x {hidden})"


def text_config(config: dict[str, Any]) -> dict[str, Any]:
    """The language-model config, unwrapped from any multimodal wrapper.

    Top-level keys are kept as a fallback: some wrappers put ``vocab_size`` or
    ``torch_dtype`` outside ``text_config``.
    """
    named = _named_stack(config)
    if named is not None:
        return _merged(config, named)
    return config


def vision_config(config: dict[str, Any]) -> dict[str, Any] | None:
    for key in _VISION_CONFIG_KEYS:
        sub = config.get(key)
        if isinstance(sub, dict) and sub:
            return sub
    return None


@dataclass
class Mapped:
    """Everything the shape needs, read out of one config."""

    num_layers: int
    hidden_size: int
    num_attention_heads: int
    num_kv_heads: int
    vocab_size: int
    head_dim: int | None
    intermediate_size: int
    gated_mlp: bool
    tie_word_embeddings: bool
    attention_bias: bool

    # MoE
    num_experts: int = 0
    num_experts_per_token: int = 0
    moe_intermediate_size: int = 0
    num_shared_experts: int = 0
    shared_expert_intermediate_size: int = 0
    moe_layer_indices: tuple[int, ...] = ()

    # Sliding window
    sliding_window: int | None = None
    layers_with_full_attention: int | None = None

    # MLA
    mla_latent_dim: int | None = None
    kv_lora_rank: int | None = None
    q_lora_rank: int | None = None
    qk_nope_head_dim: int | None = None
    qk_rope_head_dim: int | None = None
    v_head_dim: int | None = None

    # Linear-attention (Gated DeltaNet) layers, the hybrid layout Qwen3-Next,
    # Qwen3.5 and Qwen3.8 share: `layer_types` names them, and their
    # projections are sized by their own head counts rather than the
    # attention ones. 0 everywhere else.
    linear_attention_layers: int = 0
    linear_num_key_heads: int = 0
    linear_key_head_dim: int = 0
    linear_num_value_heads: int = 0
    linear_value_head_dim: int = 0
    linear_conv_kernel_dim: int = 0

    #: A hashed n-gram embedding table (Qwen3.8's per-layer embedding,
    #: `ngram_vocab_size_base` rows of `ple_embed_dim`). It is memory like any
    #: weight and a LOOKUP like `embed_tokens`: a token reads a handful of
    #: rows, never the matrix. On `Qwen/Qwen3.8-Flash-Next` it is 51.2B of the
    #: checkpoint's 180B parameters, so leaving it out halves the memory and
    #: counting it as read per token quadruples the decode cost.
    ngram_embedding_params: int = 0

    # Extras
    num_nextn_predict_layers: int = 0
    #: Whether the MTP module carries its own embedding and output head. True
    #: is DeepSeek's layout and the default; Qwen3.8 says
    #: `mtp_use_dedicated_embeddings: false` and shares the model's.
    mtp_dedicated_embeddings: bool = True
    #: The config key that declared the MTP module, so the option on screen
    #: names the key the checkpoint actually has.
    mtp_declared_by: str = ""
    # DeepSeek-V4's own speculator, which is not the MTP module above and does
    # not replace it -- deepseek-v4-flash declares both. Read here rather than
    # inferred from the architecture name for the same reason every other field
    # in this table is: the config is the thing the runtime reads too.
    #
    # `dspark_target_layer_ids` names layers the model already has, so unlike
    # `num_nextn_predict_layers` it does NOT imply a decoder layer's worth of
    # extra parameters, and nothing here converts it into one.
    #: A speculator head's OWN output vocabulary, which is smaller than the
    #: target's and is the field that makes it cheap. `AngelSlim/Qwen3-4B_eagle3`
    #: declares vocab_size 151936 and draft_vocab_size 32000, and measures
    #: 218,429,056 parameters -- which is one layer plus a 32000-row head and
    #: NO embedding at all. Charging it the target's vocab twice would price it
    #: at 778M, three and a half times over.
    draft_vocab_size: int = 0
    dspark_block_size: int = 0
    dspark_target_layer_ids: tuple[int, ...] = ()
    dspark_markov_rank: int = 0
    max_position_embeddings: int | None = None
    model_type: str = ""
    #: What a DRAFT HEAD says it was trained against, from its own
    #: ``target_model_type``. Empty for an ordinary model and for most heads --
    #: only some declare it -- so absence means "did not say", never "matches".
    #:
    #: It is the only signal that separates a vision head from a text one. The
    #: geometry cannot: ``AngelSlim/Qwen3-VL-30B-A3B-Instruct_eagle3``,
    #: ``nvidia/Qwen3-30B-A3B-Thinking-2507-Eagle3`` and
    #: ``Qwen/Qwen3-30B-A3B`` all report hidden_size 2048, vocab_size 151936
    #: and vision_params 0. The VL head declares ``target_model_type:
    #: "qwen3_vl"`` and the text head declares nothing at all.
    target_model_type: str = ""
    architectures: tuple[str, ...] = ()
    warnings: list[str] = field(default_factory=list)

    # Encoder-decoder (Whisper family). KV-cache math downstream only charges
    # the decoder's self-attention -- see kv.py -- so this flags shapes where
    # that figure is a floor, not the real number: cross-attention over the
    # encoder's own output is real cache memory this shape does not count.
    is_encoder_decoder: bool = False

    @property
    def is_moe(self) -> bool:
        return self.num_experts > 0


def map_config(config: dict[str, Any]) -> Mapped:
    """Map one config.json onto shape fields, warning wherever we had to guess."""
    warnings: list[str] = []
    root = config
    cfg = text_config(config)

    num_layers = _int(_first(cfg, _LAYER_KEYS))
    hidden_size = _int(_first(cfg, _HIDDEN_KEYS))
    num_heads = _int(_first(cfg, _HEAD_KEYS))

    # Whisper large-v3 carries num_hidden_layers but no num_attention_heads,
    # only encoder_/decoder_attention_heads. Fall back to the decoder's
    # figures, and say so: an encoder-decoder shape charged as if it were
    # decoder-only understates the weights by the size of the encoder, which
    # the parameter count from the weight index later corrects.
    is_encoder_decoder = cfg.get("is_encoder_decoder") is True
    if is_encoder_decoder:
        if num_layers is None:
            num_layers = _int(_first(cfg, _DECODER_LAYER_KEYS))
        if num_heads is None:
            num_heads = _int(_first(cfg, _DECODER_HEAD_KEYS))
        if num_layers is not None and num_heads is not None:
            warnings.append(
                "encoder-decoder config; shape describes the decoder stack "
                "only, and the encoder is counted through the measured "
                "parameter total rather than this shape"
            )

    if num_layers is None or hidden_size is None or num_heads is None:
        # No key we know by name held a stack. Go and look for one.
        #
        # Reached only here, which is the safety property worth stating: this
        # branch is the one that used to raise, so discovery cannot change the
        # shape of a model that already resolves -- it can only turn a refusal
        # into an answer.
        #
        # The ranking is what makes it safe to guess. Qwen3-Omni is the case
        # that decides the design: the stack it serves from is
        # `thinker_config.text_config`, 48 layers of 2048 with 128 experts,
        # while the only candidate one level down is `code2wav_config`, an
        # 8-layer vocoder. Taking the first or the shallowest match would
        # charge a 30B mixture-of-experts as a small vocoder, and the fit gate
        # -- the thing this project exists for -- would wave through a launch
        # that runs out of memory. Largest wins, and the largest is right.
        candidates = _discover_stacks(config)
        if candidates:
            path, chosen = max(candidates, key=lambda item: _stack_size(item[1]))
            cfg = _merged(config, chosen)
            num_layers = _int(_first(cfg, _LAYER_KEYS))
            hidden_size = _int(_first(cfg, _HIDDEN_KEYS))
            num_heads = _int(_first(cfg, _HEAD_KEYS))
            note = (
                f"shape read from {_describe(path, chosen)}: no top-level "
                f"field named a language model, so this config was searched "
                f"for one"
            )
            rejected = [
                _describe(other, sub)
                for other, sub in sorted(
                    candidates, key=lambda item: -_stack_size(item[1])
                )
                if other != path
            ]
            if rejected:
                note += (
                    f". It holds more than one transformer stack and the "
                    f"largest was chosen; not used: {', '.join(rejected)}"
                )
            # Said plainly because the number it changes is the one this
            # project refuses launches over: KV cache per token comes from the
            # stack named here, and if the wrong one was picked the fit
            # verdict is wrong in the same proportion.
            note += ". KV cache per token is charged against the stack named here"
            warnings.append(note)

    if num_layers is None or hidden_size is None or num_heads is None:
        missing = [
            name
            for name, value in (
                ("num_hidden_layers", num_layers),
                ("hidden_size", hidden_size),
                ("num_attention_heads", num_heads),
            )
            if value is None
        ]
        # Name what was looked in, not only what was absent. A checkpoint can
        # reach here for two very different reasons and the operator cannot
        # act on either without knowing which: `Systran/faster-whisper-base`
        # is a CTranslate2 export and `minishlab/potion-base-8M` is a static
        # embedding model with no attention at all -- neither has a stack to
        # find, at any depth, and no amount of searching will produce one.
        searched = len(_discover_stacks(config)) + sum(
            1 for value in config.values() if isinstance(value, dict) and value
        )
        raise KeyError(
            f"config is missing required field(s): {', '.join(missing)}"
            f" -- searched the root and {searched} sub-config(s) and found no "
            f"transformer stack"
        )

    # Grouped-query attention. Absent means multi-head with no grouping, which
    # is num_kv_heads == num_attention_heads, not 1.
    kv_heads = _int(_first(cfg, _KV_HEAD_KEYS))
    if kv_heads is None:
        if cfg.get("multi_query") is True or cfg.get("multi_query_attention") is True:
            kv_heads = 1
            warnings.append(
                "config declares multi-query attention without a KV head count; "
                "charged 1 KV head per layer"
            )
        else:
            kv_heads = num_heads
            warnings.append(
                "no num_key_value_heads in config; assuming multi-head attention "
                f"with {num_heads} KV heads (no grouping)"
            )
    elif kv_heads <= 0:
        warnings.append(f"num_key_value_heads was {kv_heads}; treating as {num_heads}")
        kv_heads = num_heads

    vocab_size = _int(_first(cfg, _VOCAB_KEYS)) or _int(_first(root, _VOCAB_KEYS))
    if vocab_size is None:
        vocab_size = 32000
        warnings.append("no vocab_size in config; assumed 32000 for the embedding estimate")

    # head_dim only when the config says so. Several architectures break the
    # hidden_size / num_heads identity and silently trusting it mis-sizes KV.
    head_dim = _int(_first(cfg, _HEAD_DIM_KEYS))

    intermediate = _int(_first(cfg, _INTERMEDIATE_KEYS))
    if intermediate is None:
        intermediate = 4 * hidden_size
        warnings.append("no intermediate_size in config; assumed 4x hidden for the MLP estimate")

    act = str(
        cfg.get("hidden_act")
        or cfg.get("hidden_activation")
        or cfg.get("activation_function")
        or ""
    ).lower()
    arch_names = tuple(root.get("architectures") or cfg.get("architectures") or ())
    model_type = str(cfg.get("model_type") or root.get("model_type") or "")
    # A head's claim about its TARGET, not about itself. Read from the root as
    # well as the text config because a head's config is flat more often than
    # not.
    target_model_type = str(
        root.get("target_model_type") or cfg.get("target_model_type") or ""
    )
    # Gated MLPs carry three matrices per layer, ungated two. Nearly everything
    # current is gated, including Gemma, whose activation name does not say so.
    gated = True
    if any(model_type.startswith(t) for t in _NON_GATED_TYPES):
        gated = False
    if any(tag in act for tag in _GATED_ACTS):
        gated = True

    # DeepSeek's spelling, then the Qwen hybrid one. `Qwen/Qwen3.8-Flash-Next`
    # declares `mtp_num_hidden_layers: 1` and ships the module in the same
    # shards (2.6B parameters under `mtp.*`), and the pinned image registers
    # `Qwen4ExpMTP` to load it.
    mtp_key = next(
        (k for k in ("num_nextn_predict_layers", "mtp_num_hidden_layers") if _int(cfg.get(k))),
        "",
    )

    mapped = Mapped(
        num_layers=num_layers,
        hidden_size=hidden_size,
        num_attention_heads=num_heads,
        num_kv_heads=kv_heads,
        vocab_size=vocab_size,
        head_dim=head_dim,
        intermediate_size=intermediate,
        gated_mlp=gated,
        tie_word_embeddings=_tie_word_embeddings(cfg, root, warnings),
        attention_bias=bool(
            cfg.get("attention_bias", cfg.get("bias", cfg.get("use_bias", False)))
        ),
        max_position_embeddings=_int(
            _first(
                cfg,
                (
                    "max_position_embeddings",
                    "n_positions",
                    "max_seq_len",
                    "seq_length",
                    # Encoder-decoder speech models state the two halves
                    # separately; the decoder's limit is the one that bounds a
                    # request. Whisper large-v3 publishes 448 here and nothing
                    # under any of the names above, so without it the planner
                    # would offer a context length vLLM then refuses to start.
                    "max_target_positions",
                ),
            )
        ),
        model_type=model_type,
        target_model_type=target_model_type,
        architectures=arch_names,
        num_nextn_predict_layers=(_int(cfg.get(mtp_key)) or 0) if mtp_key else 0,
        mtp_declared_by=mtp_key,
        mtp_dedicated_embeddings=cfg.get("mtp_use_dedicated_embeddings") is not False,
        draft_vocab_size=_int(cfg.get("draft_vocab_size")) or 0,
        dspark_block_size=_int(cfg.get("dspark_block_size")) or 0,
        dspark_target_layer_ids=_int_tuple(cfg.get("dspark_target_layer_ids")),
        dspark_markov_rank=_int(cfg.get("dspark_markov_rank")) or 0,
        warnings=warnings,
        is_encoder_decoder=is_encoder_decoder,
    )

    _map_moe(cfg, mapped)
    _map_sliding_window(cfg, mapped)
    _map_mla(cfg, mapped)
    _map_linear_attention(cfg, mapped)
    _map_ngram_embedding(cfg, mapped)
    return mapped


def _map_linear_attention(cfg: dict[str, Any], m: Mapped) -> None:
    """How many layers are Gated DeltaNet, and how wide their projections are.

    Only `layer_types` says which layers these are. The KV-cache side is
    `_map_sliding_window`'s, which charges them as windowed layers; this is
    the parameter side, because a linear-attention block is not sized by
    `num_attention_heads` -- on Qwen3.8 its value projection is 48 heads of
    128 against the full layers' 24 query heads of 256.
    """
    layer_types = cfg.get("layer_types")
    if not isinstance(layer_types, list):
        return
    _, linear = _layer_kinds(layer_types)
    key_heads = _int(cfg.get("linear_num_key_heads"))
    value_heads = _int(cfg.get("linear_num_value_heads"))
    if not linear or not key_heads or not value_heads or min(key_heads, value_heads) < 0:
        return
    m.linear_attention_layers = linear
    m.linear_num_key_heads = key_heads
    m.linear_num_value_heads = value_heads
    def positive(key: str, default: int) -> int:
        value = _int(cfg.get(key))
        return value if value and value > 0 else default

    m.linear_key_head_dim = positive("linear_key_head_dim", 128)
    m.linear_value_head_dim = positive("linear_value_head_dim", 128)
    m.linear_conv_kernel_dim = positive("linear_conv_kernel_dim", 4)


def _map_ngram_embedding(cfg: dict[str, Any], m: Mapped) -> None:
    """Qwen3.8's hashed n-gram table: rows times width, once per PLE layer.

    Measured against `nvidia/Qwen3.8-Flash-Next-NVFP4`'s headers: one table of
    51,200,245,760 parameters (128 shards of 2,500,012 x 160) for a config
    saying 20,000,000 rows, width 2560 and one PLE layer -- this formula gives
    51,200,000,000, 0.0005 percent under. More than one PLE layer has not been
    seen; it is charged a table each, which errs toward refusing.
    """
    rows = _int(cfg.get("ngram_vocab_size_base"))
    width = _int(cfg.get("ple_embed_dim"))
    if not rows or not width or rows < 0 or width < 0:
        return
    multiple = _int(cfg.get("make_ngram_vocab_size_divisible_by")) or 1
    rows = -(-rows // multiple) * multiple
    layer_ids = cfg.get("ple_layer_ids")
    tables = len(layer_ids) if isinstance(layer_ids, list) and layer_ids else 1
    m.ngram_embedding_params = rows * width * tables



def _tie_word_embeddings(
    cfg: dict[str, Any], root: dict[str, Any], warnings: list[str]
) -> bool:
    """Whether the output head shares the embedding matrix.

    HuggingFace's own default is True and the models that leave the key out
    (GPT-2, Gemma) do tie, so an absent key is not a licence to charge for a
    second vocab-sized matrix. Say so either way.
    """
    for source in (cfg, root):
        value = source.get("tie_word_embeddings")
        if value is not None:
            return bool(value)
    warnings.append(
        "config does not state tie_word_embeddings; assumed tied, as HuggingFace "
        "defaults it, which is one vocab-sized matrix rather than two"
    )
    return True

def _map_moe(cfg: dict[str, Any], m: Mapped) -> None:
    """Expert count, top-k, expert width, and which layers are sparse."""
    ffn_config = cfg.get("ffn_config") if isinstance(cfg.get("ffn_config"), dict) else {}
    experts = _int(_first(cfg, _EXPERT_COUNT_KEYS)) or _int(_first(ffn_config, _EXPERT_COUNT_KEYS))
    if not experts or experts <= 1:
        return
    top_k = _int(_first(cfg, _EXPERT_TOPK_KEYS)) or _int(_first(ffn_config, _EXPERT_TOPK_KEYS))
    if not top_k:
        top_k = 2
        m.warnings.append(
            f"MoE config declares {experts} experts but no experts-per-token; "
            "assumed 2, which under-states active parameters if wrong"
        )
    m.num_experts = experts
    m.num_experts_per_token = min(top_k, experts)

    moe_inter = _int(_first(cfg, _MOE_INTERMEDIATE_KEYS))
    if moe_inter is None:
        moe_inter = _int(_first(ffn_config, _INTERMEDIATE_KEYS)) or m.intermediate_size
    m.moe_intermediate_size = moe_inter

    m.num_shared_experts = _int(_first(cfg, ("n_shared_experts", "num_shared_experts"))) or 0
    m.shared_expert_intermediate_size = (
        _int(_first(cfg, ("shared_expert_intermediate_size", "moe_shared_expert_intermediate_size")))
        or 0
    )

    # Which layers are sparse. DeepSeek keeps the first k dense; Qwen names the
    # dense ones outright; some models sparsify every nth layer.
    dense_prefix = _int(cfg.get("first_k_dense_replace")) or 0
    mlp_only = cfg.get("mlp_only_layers")
    step = _int(cfg.get("decoder_sparse_step")) or 1
    indices = []
    for i in range(m.num_layers):
        if i < dense_prefix:
            continue
        if isinstance(mlp_only, list) and i in mlp_only:
            continue
        if step > 1 and (i - dense_prefix) % step != 0:
            continue
        indices.append(i)
    m.moe_layer_indices = tuple(indices)


def _layer_kinds(layer_types: list[Any]) -> tuple[int, int]:
    """``(full attention, linear attention)`` counts from a ``layer_types`` list.

    The one reading of the list: the KV side (`_map_sliding_window`) and the
    parameter side (`_map_linear_attention`) must agree on what a linear
    layer is, or the cache and the weights describe two different models.
    """
    kinds = [str(t).lower() for t in layer_types]
    return (
        sum(1 for t in kinds if "full" in t),
        sum(1 for t in kinds if "linear" in t),
    )


def _map_sliding_window(cfg: dict[str, Any], m: Mapped) -> None:
    """Sliding window size and how many layers still cache the full context.

    Windowed layers cache the window, not the context. Getting the count wrong
    changes KV totals by multiples on Gemma, Llama 4 and GPT-OSS.
    """
    window = _int(cfg.get("sliding_window")) or _int(cfg.get("attention_chunk_size"))
    layer_types = cfg.get("layer_types")

    # An explicit per-layer list is the only unambiguous source; use it first.
    if isinstance(layer_types, list) and layer_types:
        full, linear = _layer_kinds(layer_types)
        if full != len(layer_types):
            m.sliding_window = window
            m.layers_with_full_attention = full
            if window is None:
                m.sliding_window = 4096
                if linear == len(layer_types) - full:
                    # Gated DeltaNet keeps a fixed-size recurrent state, not a
                    # cache that grows with the context. A 4096-token window is
                    # a stand-in, and only an upper bound from a few thousand
                    # tokens of context up: Qwen3.8's fp32 state is 115.5 MB a
                    # sequence against 151 MB charged at 4096 tokens of fp8,
                    # but 75.5 MB at a 2048-token context.
                    m.warnings.append(
                        f"{linear} of {len(layer_types)} layers are linear "
                        "attention, which keeps a fixed-size state rather than a "
                        "cache; charged as a 4096-token window, which covers that "
                        "state at contexts of a few thousand tokens and up but "
                        "not below"
                    )
                else:
                    m.warnings.append(
                        "config interleaves windowed attention but names no window "
                        "size; assumed 4096"
                    )
            return
        return  # every layer is full attention

    if cfg.get("use_sliding_window") is False:
        return  # key present but disabled, e.g. Qwen2.5
    if not window:
        return

    pattern = _int(cfg.get("sliding_window_pattern"))
    model_type = m.model_type
    if pattern and pattern > 1:
        # Gemma 3: every pattern-th layer is full attention.
        m.sliding_window = window
        m.layers_with_full_attention = m.num_layers // pattern
        return
    if model_type.startswith("gemma2"):
        m.sliding_window = window
        m.layers_with_full_attention = m.num_layers // 2
        return

    max_window_layers = _int(cfg.get("max_window_layers"))
    if cfg.get("use_sliding_window") is True and max_window_layers is not None:
        # Qwen2 lineage: layers below max_window_layers keep full attention.
        m.sliding_window = window
        m.layers_with_full_attention = min(max_window_layers, m.num_layers)
        return

    no_rope = cfg.get("no_rope_layers")
    if isinstance(no_rope, list) and no_rope:
        # Llama 4: a 0 marks a NoPE layer, which attends over the full context.
        m.sliding_window = window
        m.layers_with_full_attention = sum(1 for v in no_rope if not v)
        return

    # A bare sliding_window with no pattern means every layer is windowed.
    m.sliding_window = window
    m.layers_with_full_attention = 0


def _map_mla(cfg: dict[str, Any], m: Mapped) -> None:
    """Multi-head latent attention: DeepSeek caches a compressed latent.

    ``mla_latent_dim`` is the config's KV compression dimension, ``kv_lora_rank``.
    The runtime also stores a decoupled RoPE component of ``qk_rope_head_dim``
    per layer per token on top of it. That width is carried through to
    ``ModelShape.mla_rope_dim`` (via ``Mapped.qk_rope_head_dim``), so KV
    arithmetic reads ``effective_mla_rope_dim`` rather than assuming anything;
    a warning fires only when the config leaves the key out and the property's
    64-wide fallback will be doing the guessing instead.

    ``head_dim`` is the value head dimension. DeepSeek's query heads are wider
    than its value heads (192 against 128) and neither equals
    ``hidden_size / num_attention_heads``, which is why the config's own numbers
    are read rather than derived.
    """
    kv_lora = _int(_first(cfg, ("kv_lora_rank", "kv_compression_dim", "kv_lora_dim")))
    if not kv_lora:
        return
    qk_rope = _int(cfg.get("qk_rope_head_dim")) or 0
    m.kv_lora_rank = kv_lora
    m.q_lora_rank = _int(cfg.get("q_lora_rank"))
    m.qk_nope_head_dim = _int(cfg.get("qk_nope_head_dim"))
    m.qk_rope_head_dim = qk_rope or None
    m.v_head_dim = _int(cfg.get("v_head_dim"))
    m.mla_latent_dim = kv_lora
    if m.head_dim is None:
        m.head_dim = m.v_head_dim or ((m.qk_nope_head_dim or 0) + qk_rope) or None
    if not qk_rope:
        m.warnings.append(
            "MLA config has kv_lora_rank but no qk_rope_head_dim; the resolver "
            f"cannot carry the decoupled RoPE width and falls back to charging "
            f"64, the width every known DeepSeek-family checkpoint uses, so the "
            f"true cached width is charged as {kv_lora + 64}"
        )
