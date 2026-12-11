"""A GGUF on vLLM: what vllm-gguf-plugin needs that no other launch does.

vLLM removed its own GGUF loader (vllm-project/vllm#39583); whether an image
carries the plugin is the image probe's `gguf`, answered by
`resolver/support.py`. What is here is true of a GGUF launch on ANY image
with the plugin, measured on one (docker/vllm-gguf.Dockerfile, 2026-12-09):
the flag that names its base repository, and the launches that cannot work.
"""

from __future__ import annotations

from backend.contracts import ModelShape

from backend.models.resolver.gguf_names import is_hub_gguf_blob

#: Where vLLM reads a GGUF's config and tokenizer: the repository it was
#: quantized from (`ModelShape.base_model`). Without it the plugin refuses the
#: file ("Unrecognized model ... should have a model_type key").
TOKENIZER = "--tokenizer"

#: Always rendered for a GGUF on vLLM. A GGUF carries the language model only
#: (llama.cpp ships a vision tower as a separate `mmproj` file), but vLLM
#: builds whatever the base repository's config declares -- for Qwen3.5/3.8,
#: `Qwen3_5ForConditionalGeneration`, a vision tower included, with no weights
#: to load into it: 0.87 GiB the gate never charged, and nonsense for any
#: image request. Measured on unsloth/Qwen3.8-27B-GGUF UD-Q4_K_M: 16.92 GiB
#: loaded without it, 16.05 with. A text-only base takes the flag unchanged
#: (Qwen3-0.6B Q8_0 went READY with it).
TEXT_ONLY = "--language-model-only"

#: What vLLM needs of that base repository: its config, tokenizer and chat
#: template -- never its weights, which the GGUF replaces. Measured on
#: Qwen/Qwen3-0.6B: config.json, generation_config.json, tokenizer.json,
#: tokenizer_config.json, vocab.json, merges.txt; `*.model` and `*.tiktoken`
#: are the sentencepiece and tiktoken vocabularies other families ship.
TOKENIZER_PATTERNS: tuple[str, ...] = ("*.json", "*.txt", "*.model", "*.tiktoken", "*.jinja")


def tokenizer_request(engine: str, shape: "ModelShape") -> tuple[str, None, list[str]] | None:
    """The ``(repo, revision, patterns)`` download a GGUF on vLLM needs beside
    the GGUF itself, or None for every other launch. The container runs
    ``HF_HUB_OFFLINE=1``, so ``--tokenizer``'s repository must already be in
    the cache or the engine dies looking for it."""
    if engine != "vllm" or not shape.base_model or not is_hub_gguf_blob(shape.model_id):
        return None
    return shape.base_model, None, list(TOKENIZER_PATTERNS)


def with_projector(engine: str, shape: "ModelShape", weights):
    """The GGUF's ``(repo, revision, patterns)`` download with its multimodal
    projector added, for a GGUF on vLLM whose repository has one beside it
    (`ModelShape.gguf_projector`); *weights* unchanged otherwise. Measured on
    a clean cache: vllm-gguf-plugin refuses unsloth's Qwen3.8-27B GGUF
    without one ("Could not find mm_proj for multimodal Qwen3.5/3.6 GGUF")."""
    if engine != "vllm" or weights is None or not shape.gguf_projector or not is_hub_gguf_blob(shape.model_id):
        return weights
    repo, revision, patterns = weights
    if patterns is None or shape.gguf_projector in patterns:
        return weights
    return repo, revision, [*patterns, shape.gguf_projector]


def gguf_refusal(runtime: str, shape: "ModelShape", world_size: int) -> str | None:
    """Why vLLM cannot launch this GGUF, or None -- including None for anything
    that is not a GGUF on vLLM.

    Whether the IMAGE can load GGUF at all is the support verdict's question
    (`resolver/support.py`, from the image probe's `gguf`). These are the
    three things that are true of a GGUF launch on any image with
    vllm-gguf-plugin, measured on it:

    * vLLM takes the model's config and tokenizer from ``--tokenizer``, the
      repository the GGUF was quantized from, and refuses the file without
      one ("Unrecognized model ... should have a model_type key"). The shape
      carries it (`ModelShape.base_model`, off the hub's tags).
    * so a local file, which names no repository, cannot be served here.
    * the plugin's tensor-parallel sharding splits quantization blocks
      (vllm-project/vllm-gguf-plugin#156, open), so one rank only: a split
      that loads and answers wrong is worse than a refusal.
    """
    if runtime != "vllm" or not shape.model_id.lower().endswith(".gguf"):
        return None
    if not is_hub_gguf_blob(shape.model_id):
        return (
            f"vLLM cannot launch {shape.model_id!r}: it is a file on this machine, "
            f"and vLLM reads a GGUF's config and tokenizer from the repository it "
            f"was quantized from, which a local file does not name. Name it as "
            f"hf://owner/repo/file.gguf, or serve it on llamacpp."
        )
    if not shape.base_model:
        repo = "/".join(shape.model_id.split("/")[:2])
        return (
            f"vLLM cannot launch {shape.model_id}: vLLM reads a GGUF's config and "
            f"tokenizer from the repository it was quantized from, and {repo}'s "
            f"hub card names no single base model (no base_model:quantized: tag). "
            f"Serve it on llamacpp, which reads both from the file."
        )
    from backend.models.resolver import support  # the row on the Models screen asks it too

    projector = support.gguf_projector_refusal(
        getattr(shape, "base_model_type", None), shape.gguf_projector)
    if projector is not None:
        return f"vLLM cannot launch {shape.model_id}: {projector}."
    if world_size > 1:
        return (
            f"vLLM serves a GGUF on one rank only: vllm-gguf-plugin's tensor-"
            f"parallel sharding splits quantization blocks "
            f"(vllm-project/vllm-gguf-plugin#156), and this plan has {world_size}. "
            f"Pick a single node, or serve it on llamacpp."
        )
    return None
