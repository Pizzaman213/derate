"""What a model is for: text, vision, speech, transcription or embedding.

Evidence only, and ``None`` when there is none. The name is never read:
"-Embedding" in a repository id is a publisher's habit, not a fact.

Not :class:`~backend.contracts.Modality`. That names the endpoint family a
model answers on, so it has no ``vision`` (a vision model chats on the same
route as a text one) and it has to have an answer, where this may not.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .support import GGUF_ARCHITECTURE_NAMES, modality_for

#: The hub's pipeline tags that name a kind. A tag missing here has no kind on
#: this screen, which is an answer: see :func:`kind_for`.
KIND_OF_TAG: dict[str, str] = {
    "text-generation": "text",
    "image-text-to-text": "vision",
    "image-to-text": "vision",
    # Gemma-3n, Qwen-Omni: they read images, whatever else they do.
    "any-to-any": "vision",
    "text-to-speech": "speech",
    "automatic-speech-recognition": "transcription",
    "feature-extraction": "embedding",
    "sentence-similarity": "embedding",
    "text-ranking": "embedding",
}


def kind_for_tag(tag: str | None) -> str | None:
    return KIND_OF_TAG.get(tag or "")


def kind_for(
    architectures: Iterable[str] = (),
    *,
    pipeline_tag: str | None = None,
    pools: bool = False,
    vision: bool = False,
) -> str | None:
    """The kind this evidence supports, strongest first.

    An architecture in this build's audio table; files saying the model pools
    its output into one vector (Qwen3-Embedding is a ``Qwen3ForCausalLM``, so
    its class would say text); the publisher's tag; a vision tower; a
    ``*ForCausalLM`` class, or a GGUF architecture derate knows. A tag with
    no kind ends the search: its publisher said what the model is, and
    "translation" is not ours to overrule because the class generates text.
    """
    names = list(architectures or ())
    audio = modality_for(names)
    if audio != "text":
        return audio
    if pools:
        return "embedding"
    if pipeline_tag:
        return kind_for_tag(pipeline_tag)
    if vision:
        return "vision"
    if any(str(n).endswith("ForCausalLM") or n in GGUF_ARCHITECTURE_NAMES for n in names):
        return "text"
    return None


#: The warning on a resolution made from config.json alone. :func:`kind_on_record`
#: looks for it in resolutions already cached, so new words need a new
#: ``cache.SCHEMA_VERSION``.
HUB_RECORD_UNREAD = (
    "the hub's model record could not be read; parameter counts come "
    "from the config rather than from the weight index"
)


def kind_on_record(cached) -> str | None:
    """The kind a cached resolution may claim. Text is not claimed when the
    hub's record failed: the class generates text, and the file that would say
    otherwise was never seen."""
    if cached.kind == "text" and HUB_RECORD_UNREAD in cached.warnings:
        return None
    return cached.kind


def kind_from_evidence(evidence: Mapping[str, Any] | None) -> str | None:
    """:func:`kind_for`, off what a node read from its own disk
    (``cluster/registry/evidence.py``). None from a node too old to say."""
    if not isinstance(evidence, Mapping):
        return None
    # Another machine wrote this: what is not text is not a name.
    names = evidence.get("architectures")
    tag = evidence.get("pipeline_tag")
    return kind_for(
        [n for n in names if isinstance(n, str)] if isinstance(names, (list, tuple)) else (),
        pipeline_tag=tag if isinstance(tag, str) else None,
        pools=bool(evidence.get("pools")),
        vision=bool(evidence.get("vision")),
    )
