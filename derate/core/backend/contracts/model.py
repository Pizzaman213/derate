"""ModelShape. 00-architecture.md section 4.2.

Day-0 file. Transcribed from the architecture doc, not designed here.
"""

from __future__ import annotations

from dataclasses import dataclass

from .quant import BYTES_PER_PARAM


@dataclass(frozen=True)
class ModelShape:
    model_id: str
    num_layers: int
    hidden_size: int
    num_attention_heads: int
    num_kv_heads: int  # NOT num_attention_heads. GQA ratio matters.
    vocab_size: int
    total_params: int
    dtype: str  # key into BYTES_PER_PARAM

    head_dim: int | None = None

    # Mixture of experts
    num_experts: int = 0
    num_experts_per_token: int = 0
    active_params: int | None = None

    # Sliding window attention. Derived from `cache_layout` when there is one,
    # and kept for readers that predate it.
    sliding_window: int | None = None
    layers_with_full_attention: int | None = None

    #: What each layer keeps per sequence, as groups of
    #: ``(kind, layers, kv_heads, head_dim, window, state_bytes)`` with kind one
    #: of ``full``, ``window``, ``stand_in``, ``state`` or ``none``
    #: (`models/resolver/cache_layout.py`). It is what `fit/kv.py` prices when
    #: present: a recurrent or Mamba layer's fixed state, a cache-free MoE
    #: block, and full layers whose head count differs from the windowed ones,
    #: none of which the two fields above can say. None means the older
    #: reading applies (MLA, encoder-decoder, Qwen4, a shape stored before it).
    cache_layout: tuple[tuple[str, int, int, int, int, int], ...] | None = None
    #: How many times the layer stack runs per token (a looped model such as
    #: Nanbeige4.2). Each pass keeps its own cache and reads every weight.
    num_loops: int = 1
    #: The cache precision the checkpoint itself declares (ModelOpt's
    #: ``kv_cache_quant_algo``), as a KV dtype name. vLLM uses it whenever a
    #: launch leaves the KV dtype on auto; None when the checkpoint is silent.
    kv_cache_dtype: str | None = None
    #: The prefill chunk vLLM raises itself to for this model, in tokens, when
    #: it is more than the default: one whole video, for a model whose image
    #: tokens attend both ways. A windowed layer reserves room for it.
    min_chunk_tokens: int = 0
    #: The cosine and sine tables vLLM keeps on every rank, one per kind of
    #: rotary position: a row for each position of the model's own window,
    #: whatever context is served (`models/resolver/rotary.py`). 0 for a model
    #: with no rotary positions, and for a shape stored before 2026-12-15.
    position_table_bytes: int = 0
    #: A dense layer's feed-forward width (config ``intermediate_size``, or four
    #: times the hidden size where it names none); 0 in an older stored shape.
    intermediate_size: int = 0
    #: The model takes images and lets their tokens attend both ways (Gemma 3).
    #: It decides which attention kernel vLLM can use (`models/fit/engine_room.py`).
    bidirectional_images: bool = False
    #: Layers that hold experts. DeepSeek V3's first three of 61 are dense. 0 is
    #: not read, and every layer of an expert model is then taken to be one.
    moe_layers: int = 0

    # Multi-head latent attention (DeepSeek family)
    mla_latent_dim: int | None = None
    # Width of the decoupled RoPE component cached per token alongside the
    # MLA latent (config key qk_rope_head_dim); true cached width per layer
    # per token is mla_latent_dim + mla_rope_dim; None for non-MLA models or
    # when the config key is absent.
    mla_rope_dim: int | None = None

    # Replicated per node when sharding, never split
    vision_params: int = 0

    # Routed expert weights: the mirror of vision_params. That one is held
    # whole by every rank; this one is SPLIT across expert-parallel ranks,
    # because `--enable-expert-parallel` places num_experts/ep of them on
    # each. Shared experts are not counted here -- they are read on every
    # token by every rank and stay whole, like any dense weight.
    #
    # 0 means "not derived", never "no experts", and it degrades in the
    # refusing direction: the fit gate then charges the whole checkpoint to
    # every rank, which is what it did for every model before this field
    # existed.
    routed_expert_params: int = 0

    # Encoder-decoder (Whisper family). KV cache math (fit/kv.py) only prices
    # the decoder's self-attention, so on a shape where this is True that
    # figure is a floor: cross-attention cache over the encoder's own output
    # is real memory it does not count.
    is_encoder_decoder: bool = False

    #: (full_layers, linear_layers, conv_bytes, temporal_bytes, index_head_dim,
    #: index_compress_ratio, ple_layers, ple_bytes); None for other layouts.
    qwen4_cache: tuple[int, ...] | None = None

    #: Bytes of Qwen4's n-gram PLE tables (``*.ngram_embedding.*``), measured
    #: from the shard headers. vLLM's Engram never puts them in device memory:
    #: they live in pinned host RAM or are read from the checkpoint on disk. A
    #: unified pool (GB10) still pays for them; a discrete card does not.
    #: None means not measured, and the gate then charges the whole checkpoint.
    host_table_bytes: int | None = None

    # The HuggingFace repository a GGUF was quantized from, read off the GGUF
    # repository's own `base_model:quantized:` tag. vLLM (through
    # vllm-gguf-plugin) takes a GGUF's config and tokenizer from it
    # (`--tokenizer`), and without one refuses the file outright. None for
    # anything that is not a hub GGUF, and for a GGUF whose repository names
    # no single base -- which vLLM then refuses up front.
    base_model: str | None = None

    # That base model's `model_type`, from its config.json: vllm-gguf-plugin
    # decides by it, not by the file's ggml name (a Mistral GGUF is `llama`
    # in its header and is refused by the plugin as `mistral`). None when
    # there is no base; "" when its config could not be read.
    base_model_type: str | None = None

    # The multimodal projector (`*mmproj*.gguf`) beside a hub GGUF in its own
    # repository, chosen as vllm-gguf-plugin chooses one. The plugin refuses a
    # Qwen3.5/3.8 GGUF whose base config declares vision unless one is beside
    # the backbone, and the container cannot fetch it (HF_HUB_OFFLINE=1), so
    # a vLLM launch downloads it too; `--language-model-only` keeps vLLM from
    # loading it. None when the repository has none there.
    gguf_projector: str | None = None

    @property
    def is_moe(self) -> bool:
        return self.num_experts > 0

    @property
    def effective_head_dim(self) -> int:
        if self.head_dim is not None:
            return self.head_dim
        return self.hidden_size // self.num_attention_heads

    @property
    def effective_mla_rope_dim(self) -> int:
        """Decoupled-RoPE width to charge per token alongside the MLA latent.

        0 for non-MLA shapes. When the shape is MLA but the config did not
        carry qk_rope_head_dim, fall back to 64 -- the width every known
        DeepSeek-family checkpoint uses; charging it errs in the OOM-safe
        direction. All KV-cache math must charge
        mla_latent_dim + effective_mla_rope_dim, never the latent alone.
        """
        if self.mla_latent_dim is None:
            return 0
        if self.mla_rope_dim is not None:
            return self.mla_rope_dim
        return 64

    @property
    def effective_active_params(self) -> int:
        if self.active_params is not None:
            return self.active_params
        return self.total_params

    def bytes_per_param(self) -> float:
        try:
            return BYTES_PER_PARAM[self.dtype]
        except KeyError:
            raise KeyError(
                "unknown dtype %r; add it to derate/core/backend/contracts/quant.py" % self.dtype
            ) from None
