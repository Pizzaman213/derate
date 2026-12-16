"""Parameter accounting.

Two jobs. First, split a model's parameters into buckets -- embedding,
attention, dense MLP, routed experts, shared experts, vision tower, multi-token
prediction -- because capacity depends on the total while decode speed depends
on what is read per token, and on a model like GPT-OSS-120B those differ by an
order of magnitude.

Second, reconcile that analytic split against the real parameter count read off
the weight index. The analytic figure is never the answer for ``total_params``:
it is the ratio that lets us split a measured total. The measured total wins.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .config_map import Mapped, _int


@dataclass
class ParamBreakdown:
    """Analytic parameter split. Every field is a count, not bytes."""

    embedding: int = 0
    lm_head: int = 0
    attention: int = 0
    dense_mlp: int = 0
    routed_experts: int = 0
    shared_experts: int = 0
    router: int = 0
    norms: int = 0
    #: Multi-token-prediction / "nextn" module. Present in the checkpoint,
    #: not loaded by a runtime unless speculative decoding is turned on.
    mtp: int = 0
    #: Vision tower. Replicated on every node when sharding, never split.
    vision: int = 0
    #: A hashed n-gram embedding table (Qwen3.8). Loaded, so in ``total``; a
    #: lookup, so out of the active split, exactly like ``embedding``.
    ngram_embedding: int = 0

    @property
    def total(self) -> int:
        """Everything a runtime loads by default. Excludes the MTP module."""
        return (
            self.embedding
            + self.lm_head
            + self.attention
            + self.dense_mlp
            + self.routed_experts
            + self.shared_experts
            + self.router
            + self.norms
            + self.vision
            + self.ngram_embedding
        )

    @property
    def total_with_mtp(self) -> int:
        """Everything in the checkpoint, which is what a weight index counts."""
        return self.total + self.mtp

    def as_dict(self) -> dict[str, int]:
        data = {k: int(v) for k, v in asdict(self).items()}
        data["total"] = self.total
        # Both totals, because they answer different questions and a reader
        # comparing our figure against the repo's own "N B parameters" needs
        # the second one to see why they differ. `total` is what a runtime
        # loads; `total_with_mtp` is what the weight index counts.
        data["total_with_mtp"] = self.total_with_mtp
        return data


def attention_params_per_layer(m: Mapped) -> int:
    """Projection weights for one attention block."""
    hidden = m.hidden_size
    heads = m.num_attention_heads

    if m.kv_lora_rank:  # multi-head latent attention
        qk_nope = m.qk_nope_head_dim or 0
        qk_rope = m.qk_rope_head_dim or 0
        v_dim = m.v_head_dim or qk_nope or (m.head_dim or hidden // heads)
        q_head = qk_nope + qk_rope or (m.head_dim or hidden // heads)
        if m.q_lora_rank:
            q = hidden * m.q_lora_rank + m.q_lora_rank * heads * q_head
        else:
            q = hidden * heads * q_head
        kv_a = hidden * (m.kv_lora_rank + qk_rope)
        kv_b = m.kv_lora_rank * heads * (qk_nope + v_dim)
        out = heads * v_dim * hidden
        return q + kv_a + kv_b + out

    head_dim = m.head_dim or (hidden // heads)
    q = hidden * heads * head_dim
    k = hidden * m.num_kv_heads * head_dim
    v = k
    out = heads * head_dim * hidden
    total = q + k + v + out
    if m.attention_bias:
        total += heads * head_dim + 2 * m.num_kv_heads * head_dim + hidden
    return total


def linear_attention_params_per_layer(m: Mapped) -> int:
    """Projection weights for one Gated DeltaNet block.

    Qwen3-Next's layout: one fused input projection for q, k, v and the
    output gate z, a small one for the beta and decay gates, a depthwise
    convolution over q/k/v, and the output projection. Checked against
    `nvidia/Qwen3.8-Flash-Next-NVFP4`'s headers, where 36 such layers hold
    2,087M parameters; this gives 2,085M.
    """
    hidden = m.hidden_size
    qk = 2 * m.linear_num_key_heads * m.linear_key_head_dim
    v = m.linear_num_value_heads * m.linear_value_head_dim
    in_proj = hidden * (qk + 2 * v) + hidden * 2 * m.linear_num_value_heads
    conv = (qk + v) * m.linear_conv_kernel_dim
    out = v * hidden
    per_head = 2 * m.linear_num_value_heads + m.linear_value_head_dim  # A, dt, norm
    return in_proj + conv + out + per_head


def _mlp_params(hidden: int, intermediate: int, gated: bool) -> int:
    return (3 if gated else 2) * hidden * intermediate


def _expert_params(m: Mapped) -> int:
    """One routed expert: an MLP over the hidden width, or over the latent
    width where the experts run in one (`moe_latent_size`)."""
    width = m.moe_latent_size or m.hidden_size
    return _mlp_params(width, m.moe_intermediate_size or m.intermediate_size, m.gated_mlp)


def vision_tower_params(vision_cfg: dict[str, Any] | None, text_hidden: int) -> int:
    """Rough parameter count for a vision tower, from its own sub-config.

    An estimate, and flagged as one: vision configs are the least standardised
    corner of the ecosystem. It is small next to the language model and it is
    replicated per node, so being a few percent out costs little.
    """
    if not vision_cfg:
        return 0
    layers = _int(
        vision_cfg.get("num_hidden_layers")
        or vision_cfg.get("depth")
        or vision_cfg.get("n_layer")
        or vision_cfg.get("num_layers")
    )
    hidden = _int(
        vision_cfg.get("hidden_size")
        or vision_cfg.get("embed_dim")
        or vision_cfg.get("width")
        or vision_cfg.get("d_model")
    )
    if not layers or not hidden:
        return 0
    intermediate = _int(
        vision_cfg.get("intermediate_size")
        or vision_cfg.get("mlp_dim")
        or vision_cfg.get("ffn_hidden_size")
    ) or 4 * hidden
    act = str(vision_cfg.get("hidden_act") or vision_cfg.get("act_layer") or "").lower()
    gated = any(tag in act for tag in ("silu", "swiglu", "geglu", "glu"))
    per_layer = 4 * hidden * hidden + _mlp_params(hidden, intermediate, gated) + 6 * hidden
    total = layers * per_layer

    patch = _int(vision_cfg.get("patch_size") or vision_cfg.get("spatial_patch_size")) or 14
    channels = _int(vision_cfg.get("num_channels") or vision_cfg.get("in_chans")) or 3
    temporal = _int(vision_cfg.get("temporal_patch_size")) or 1
    total += channels * patch * patch * temporal * hidden

    image_size = _int(vision_cfg.get("image_size"))
    if image_size:
        total += (image_size // patch) ** 2 * hidden  # learned position embedding

    out_hidden = _int(vision_cfg.get("out_hidden_size")) or text_hidden
    total += hidden * out_hidden * 2  # projector into the language model
    return int(total)


def analytic_breakdown(m: Mapped, vision_cfg: dict[str, Any] | None = None) -> ParamBreakdown:
    """Parameter split derived from the config alone."""
    hidden = m.hidden_size
    layers = m.num_layers
    b = ParamBreakdown()

    if m.draft_vocab_size:
        # A speculative-decoding head, not a model. It reads the target's
        # embedding rather than carrying one, and its output head covers only
        # its own reduced vocabulary -- which is the whole reason a head is
        # cheap enough to be worth running.
        #
        # Both halves are measured rather than assumed.
        # `AngelSlim/Qwen3-4B_eagle3` (1 layer, hidden 2560, vocab 151936,
        # draft_vocab 32000) reports 218,429,056 parameters on the hub. One
        # layer plus a 32000-row head is 218M; add the target's embedding and
        # it would be 607M, add a full-vocab head as well and 778M. Only the
        # first reading matches the shards.
        b.embedding = 0
        b.lm_head = m.draft_vocab_size * hidden
    else:
        b.embedding = m.vocab_size * hidden
        b.lm_head = 0 if m.tie_word_embeddings else m.vocab_size * hidden
    linear = min(m.linear_attention_layers, layers)
    moe_layers = set(m.moe_layer_indices) if m.is_moe else set()
    if m.hybrid_blocks:
        # One block per layer: attention, a Mamba2 mixer, a dense MLP or an
        # MoE block, never two of them, so each is counted on its own layers.
        attention, mamba, mlp, _ = m.hybrid_blocks
        b.attention = attention * attention_params_per_layer(m) + mamba * m.mamba_params_per_layer
        b.norms = layers * hidden + hidden
        dense_layers = mlp
    else:
        b.attention = (layers - linear) * attention_params_per_layer(m)
        if linear:
            b.attention += linear * linear_attention_params_per_layer(m)
        b.norms = layers * 2 * hidden + hidden
        dense_layers = layers - len(moe_layers)
    b.ngram_embedding = m.ngram_embedding_params
    b.dense_mlp = dense_layers * _mlp_params(hidden, m.intermediate_size, m.gated_mlp)

    if moe_layers:
        moe_inter = m.moe_intermediate_size or m.intermediate_size
        b.routed_experts = len(moe_layers) * m.num_experts * _expert_params(m)
        b.router = len(moe_layers) * hidden * m.num_experts
        shared = 2 * hidden * m.moe_latent_size  # into the latent and back out
        if m.shared_expert_intermediate_size:
            shared += m.num_shared_experts * _mlp_params(
                hidden, m.shared_expert_intermediate_size, m.gated_mlp
            ) if m.num_shared_experts else _mlp_params(
                hidden, m.shared_expert_intermediate_size, m.gated_mlp
            )
        elif m.num_shared_experts:
            shared += m.num_shared_experts * _mlp_params(hidden, moe_inter, m.gated_mlp)
        b.shared_experts = len(moe_layers) * shared

    if m.num_nextn_predict_layers:
        # One extra decoder layer plus its own embedding, head and projection.
        per_layer_mlp = (
            _expert_params(m) * m.num_experts
            if m.is_moe
            else _mlp_params(hidden, m.intermediate_size, m.gated_mlp)
        )
        one = (
            attention_params_per_layer(m)
            + per_layer_mlp
            + (hidden * m.num_experts if m.is_moe else 0)
            + 2 * hidden * hidden  # eh_proj
        )
        if m.mtp_dedicated_embeddings:
            one += 2 * m.vocab_size * hidden  # its own embedding and head
        b.mtp = m.num_nextn_predict_layers * one

    b.vision = vision_tower_params(vision_cfg, hidden)
    return b


@dataclass
class ParamAccounting:
    """The reconciled answer: what to put in ``ModelShape``."""

    total_params: int
    active_params: int | None
    vision_params: int
    breakdown: ParamBreakdown
    warnings: list[str]
    #: Routed expert parameters, capped against the measured total the same way
    #: the active-parameter split caps them -- one value, computed once, used
    #: for both. The fit gate divides these by the expert-parallel degree; 0
    #: means they could not be sized, and the gate then charges them whole.
    routed_expert_params: int = 0


def reconcile(
    m: Mapped,
    breakdown: ParamBreakdown,
    measured_total: int | None,
) -> ParamAccounting:
    """Combine a measured parameter count with the analytic split.

    The measured total is authoritative for capacity. The analytic split only
    decides how that total divides into "read every token" and "read when the
    router picks you".
    """
    warnings: list[str] = []
    analytic_total = breakdown.total

    if measured_total and measured_total > 0:
        total = measured_total
        if breakdown.mtp:
            # A weight index counts the MTP module; no runtime loads it unless
            # speculative decoding is enabled. Charging it would refuse launches
            # that would in fact fit.
            total = measured_total - breakdown.mtp
            warnings.append(
                f"excluded a {breakdown.mtp / 1e9:.1f}B-parameter multi-token-prediction "
                "module that the checkpoint carries but runtimes do not load by "
                "default; enabling speculative decoding adds it back"
            )
        if analytic_total > 0:
            drift = abs(total - analytic_total) / analytic_total
            if drift > 0.05:
                warnings.append(
                    f"weight index total ({total / 1e9:.1f}B) and the config-derived "
                    f"estimate ({analytic_total / 1e9:.1f}B) disagree by {drift * 100:.0f} "
                    "percent; the active-parameter split is approximate"
                )
    else:
        total = analytic_total
        warnings.append(
            "no trusted weight count was available; total parameters are derived "
            "from the config and may be a few percent out"
        )

    active: int | None = None
    # Computed once and used twice: it decides the active-parameter split
    # below, and it is what the fit gate divides by the expert-parallel
    # degree. Two derivations of "how much of this checkpoint is routed
    # experts" would be two answers that can disagree.
    routed = 0
    if m.is_moe:
        # Kimi K2 is 98.9 percent routed experts, so the cap that stops a
        # nonsense split has to sit above that.
        routed = min(breakdown.routed_experts, int(total * 0.995))
        if routed <= 0:
            warnings.append(
                "MoE model whose expert parameters could not be sized; active "
                "parameters reported as the total, which under-states decode speed"
            )
        else:
            fraction = m.num_experts_per_token / m.num_experts
            # Read per token: everything except the experts the router skipped.
            # The input embedding is a lookup of one row, not a matrix read, so
            # it does not stream; the output head does and stays counted. An
            # n-gram table is the same kind of lookup.
            lookups = breakdown.embedding + breakdown.ngram_embedding
            active = total - lookups - int(routed * (1.0 - fraction))
            active = max(active, int(total * 0.01))

    return ParamAccounting(
        total_params=int(total),
        active_params=int(active) if active is not None else None,
        vision_params=int(breakdown.vision),
        breakdown=breakdown,
        warnings=warnings,
        routed_expert_params=int(max(0, routed)),
    )
