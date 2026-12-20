"""Resolver-owned types. The contract type ``ModelShape`` carries no room for
provenance, warnings or a support verdict, so those ride alongside it here.

``resolve()`` satisfies ``ResolverPort`` and returns the bare ``ModelShape``.
``resolve_full()`` returns the ``Resolution``, which is what the UI and the
deployment manager should show a human before anything is launched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

from backend.contracts import ModelShape

if TYPE_CHECKING:
    # Annotation only. This module is the resolver's type floor -- it imports
    # nothing from its siblings -- and importing one here to name a field's
    # element type would make it the first exception.
    from .speculators import SpeculativeOption


class ResolverError(RuntimeError):
    """Base for every failure this component raises."""


class ModelNotFound(ResolverError):
    """No such model id, or the repo has no config we can read."""


class MetadataUnavailable(ResolverError):
    """The repo exists but the metadata we need could not be fetched."""


class UnsupportedArchitecture(ResolverError):
    """The config is readable but not a shape we can describe honestly."""


class ParamSource(str, Enum):
    """Where ``total_params`` came from, best first."""

    SAFETENSORS_HEADERS = "safetensors_headers"  # exact, per-tensor
    HUB_SAFETENSORS_INDEX = "hub_safetensors_index"  # hub's per-dtype tally
    INDEX_TOTAL_SIZE = "index_total_size"  # shard bytes / bytes per element
    GGUF_TENSORS = "gguf_tensors"  # exact, per-tensor
    CONFIG_ESTIMATE = "config_estimate"  # analytic, last resort


class QuantSource(str, Enum):
    """Where ``dtype`` came from, best first."""

    QUANT_CONFIG = "quantization_config"
    HF_QUANT_CONFIG = "hf_quant_config.json"
    GGUF_FILE_TYPE = "gguf_file_type"
    TORCH_DTYPE = "torch_dtype"
    REPO_NAME = "repo_name"
    OVERRIDE = "caller_override"
    DEFAULTED = "defaulted"  # nothing said; bf16 plus a warning


class SupportLevel(str, Enum):
    SUPPORTED = "supported"  # verified to load on this runtime
    UNVERIFIED = "unverified"  # plausible, not on our known-good list
    UNSUPPORTED = "unsupported"  # known not to load


@dataclass(frozen=True)
class RuntimeSupport:
    runtime: str  # "vllm" | "sglang"
    level: SupportLevel
    reason: str
    #: The runtime image's own version string, when a probe has run --
    #: ``ImageProbe.version``. ``None`` on a machine with no docker or no
    #: image pulled, which is the same "older answer, not a wrong one"
    #: fallback the rest of this module already makes for the probe itself.
    version: str | None = None

    @property
    def ok(self) -> bool:
        return self.level is SupportLevel.SUPPORTED

    def as_tuple(self) -> tuple[bool, str]:
        return self.ok, self.reason


@dataclass(frozen=True)
class QuantVariant:
    """One obtainable set of weights for a model.

    The unit a person actually picks. ``repo_id`` is what would be launched --
    a quantization is a different repository, not a flag, because neither serve
    command template carries ``--quantization`` and the only model identifier
    they interpolate is the repo id.

    ``label`` is kept beside ``dtype`` on purpose. ``dtype`` is the canonical
    key this codebase prices with; ``label`` is what the publisher called it,
    and rendering "q4_k_m" for a file named "UD-Q4_K_XL" would be a paraphrase
    of a string somebody else chose.

    ``file_bytes`` is a measurement or it is ``None``. It is never a table
    estimate -- for a GGUF variant the hub reports the real size, and an
    Unsloth Dynamic mix has no fixed bits-per-weight for a table to hold.
    """

    dtype: str
    label: str
    repo_id: str
    source: str  # "self" | "repo_name" | "tags" | "gguf_file"
    gguf_file: str | None = None
    file_bytes: int | None = None
    downloads: int | None = None
    launchable: bool = True
    note: str = ""
    #: Files in this quantization. Greater than one when llama.cpp split the
    #: build; ``file_bytes`` is their sum, and ``gguf_file`` names only the
    #: first, so without this the size and the filename disagree about how much
    #: is being described.
    shard_count: int = 1
    #: Every file in the set, in shard order. ``gguf_file`` is the first of
    #: these. Carried so a screen can show what a summed size is the sum *of*
    #: rather than asserting a count nobody can check.
    shard_files: tuple[str, ...] = ()
    #: The largest of them when they are safetensors, 0 otherwise
    #: (`FitRequest.load_file_bytes`).
    load_file_bytes: int = 0
    #: A GGUF's ggml architecture (``general.architecture``, e.g. ``qwen3``),
    #: as the hub read it from the repository's files. Which engines load a
    #: GGUF depends on it, not only on the format. None when not a GGUF or
    #: the hub did not say.
    gguf_architecture: str | None = None
    #: The model THIS row's repository says it was quantized from (its own
    #: `base_model:quantized:` tag), and the projector beside its file: what
    #: the plan reads for this file, so the row is judged on the same facts.
    gguf_base: str | None = None
    gguf_projector: str | None = None


@dataclass(frozen=True)
class QuantRequirement:
    """What silicon a quantization scheme needs."""

    dtype: str
    native_compute_capability: float | None
    emulated_below_native: bool
    note: str

    def check(self, compute_capability: str) -> tuple[bool, str]:
        """Can a device at this compute capability run this scheme?"""
        need = self.native_compute_capability
        if need is None:
            return True, f"{self.dtype} needs no special compute capability"
        try:
            have = float(compute_capability)
        except (TypeError, ValueError):
            return False, (
                f"compute capability {compute_capability!r} is unreadable; "
                f"{self.dtype} needs sm_{need}"
            )
        if have >= need:
            return True, f"{self.dtype} is native at sm_{compute_capability}"
        if self.emulated_below_native:
            return True, (
                f"{self.dtype} runs emulated at sm_{compute_capability}; "
                f"native from sm_{need}. {self.note}".strip()
            )
        return False, (
            f"{self.dtype} needs sm_{need}, node reports sm_{compute_capability}. "
            f"{self.note}".strip()
        )


@dataclass(frozen=True)
class SupportVerdict:
    """Whether the runtimes can actually load this, quantization included."""

    architectures: tuple[str, ...]
    runtimes: tuple[RuntimeSupport, ...]
    quant: QuantRequirement

    def for_runtime(self, runtime: str) -> RuntimeSupport:
        want = runtime.strip().lower()
        for entry in self.runtimes:
            if entry.runtime == want:
                return entry
        return RuntimeSupport(
            runtime=want,
            level=SupportLevel.UNVERIFIED,
            reason=f"no support data for runtime {runtime!r}",
        )

    @property
    def any_runtime_ok(self) -> bool:
        return any(entry.ok for entry in self.runtimes)


@dataclass
class Resolution:
    """A ``ModelShape`` plus everything a human needs to trust it."""

    shape: ModelShape
    revision: str  # commit sha when known, else the requested ref
    param_source: ParamSource
    quant_source: QuantSource
    support: SupportVerdict
    warnings: list[str] = field(default_factory=list)
    #: Real bytes the weights occupy on disk, when a source could tell us.
    #: Mixed-precision repos (MXFP4 experts with bf16 attention) cost more than
    #: ``total_params * bytes_per_param``; prefer this when it is not None.
    weight_bytes: int | None = None
    architectures: tuple[str, ...] = ()
    model_type: str = ""
    #: The ROOT config.json's own `model_type` (a vision model's wrapper,
    #: `gemma3`, where `model_type` is its text stack's, `gemma3_text`): what
    #: vllm-gguf-plugin keys a GGUF of this model on. Empty for a GGUF and
    #: for an entry cached before the field.
    config_model_type: str = ""
    #: What a draft head declares it was TRAINED AGAINST, from its own
    #: ``target_model_type``. Empty for an ordinary model and for the many
    #: heads that do not say -- absence is "did not declare", never "matches",
    #: and `speculators.head_option` refuses only on a declared MISMATCH.
    target_model_type: str = ""
    max_position_embeddings: int | None = None
    #: The RoPE scaling the config already applies, in words, or "" for plain
    #: RoPE and for an entry cached before the field (`rotary.scaling`).
    rope_scaling: str = ""
    #: The base a YaRN override has to repeat; 0 where one cannot be applied
    #: (`rotary.plain_theta`), and for a GGUF.
    rope_theta: float = 0.0
    #: Bytes of the largest safetensors file a runtime reads, 0 for GGUF and
    #: when the files are not sized (`FitRequest.load_file_bytes`).
    load_file_bytes: int = 0
    #: Analytic parameter split, for whoever wants to see the arithmetic.
    param_breakdown: dict[str, int] = field(default_factory=dict)
    #: Speculative-decoding methods this checkpoint can be served with, from
    #: ``speculators.detect``. Never empty on a resolution this build produced
    #: -- ngram needs no model support -- but empty on one restored from a
    #: cache written before this field existed, which is why nothing may read
    #: it as "this model supports none".
    speculators: tuple["SpeculativeOption", ...] = ()
    #: A DFlash draft head's ``block_size``: one verified position plus the
    #: drafted ones, so it drafts ``draft_block_size - 1`` per step. 0 when the
    #: repository is not a DFlash head or does not say.
    draft_block_size: int = 0
    resolved_at: float = 0.0
    from_cache: bool = False
    #: The repository ships Python (``auto_map`` in config.json, or a ``.py``
    #: file) that ``--trust-remote-code`` would execute inside the container.
    remote_code: bool = False
    #: ``auto_map`` names ``AutoConfig``: reading the config at all may need that
    #: Python. A ``.py`` file alone does not (Qwen4 ships one and no auto_map).
    remote_config: bool = False
    #: What the model is for, as evidence: the hub's own tag, whether the repo
    #: says its output is pooled into one vector, whether it has a vision
    #: tower. ``kind`` reads them.
    pipeline_tag: str | None = None
    pools: bool = False
    vision: bool = False
    elapsed_ms: float = 0.0

    @property
    def model_id(self) -> str:
        return self.shape.model_id

    @property
    def modality(self) -> str:
        """Which endpoint family this model answers on: text, embedding,
        speech or transcription.

        A reranker's kind is embedding, and its route is not: it scores pairs
        on ``/v1/rerank``, so it keeps the text family it always had.

        Derived rather than stored, so nothing has to be re-cached when a new
        architecture joins the audio table -- and so a resolution written by
        an older build reports the current answer rather than a stale one.
        The import is function-local because ``support`` imports this module.
        """
        from .support import modality_for

        if self.kind == "embedding" and self.pipeline_tag != "text-ranking":
            return "embedding"
        return modality_for(self.architectures)

    @property
    def kind(self) -> str | None:
        """What this model is for, or None. See ``kind.kind_for``."""
        from .kind import kind_for

        return kind_for(
            self.architectures,
            pipeline_tag=self.pipeline_tag,
            pools=self.pools,
            vision=self.vision,
        )

    def effective_weight_bytes(self) -> int:
        """Bytes to charge for weights. Never smaller than the dtype figure."""
        dtype_bytes = int(self.shape.total_params * self.shape.bytes_per_param())
        if self.weight_bytes is None:
            return dtype_bytes
        return max(dtype_bytes, self.weight_bytes)
