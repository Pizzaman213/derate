"""Ask the runtime image what it can load, instead of keeping a list.

The support table in ``support.py`` is a hand-copied claim about somebody
else's software, and it goes stale in the one direction nobody notices: it
keeps refusing models that started working. ``Gemma4ForConditionalGeneration``
was refused with "not in vllm's supported architecture list" while the pinned
image had been able to load it all along, and the same morning the same list
was refusing DeepSeek-V4, Qwen3-Next, Qwen3.5/3.6/3.8, LFM2.5 and
llava-onevision. Every one of those is a launch the operator was told was
impossible.

vLLM and SGLang both know the answer exactly -- each keeps a model registry as
a dict in the image -- so this module asks each and caches what it says. The
static set stays as the fallback for a coordinator with no docker, no image,
or a runtime with no script here at all (``tts``), which is a real deployment:
nothing here ever fails a startup or a resolve.

Three rules, each of which a simpler version of this got wrong:

**Never pull.** ``docker image inspect`` runs first and a miss is ``None``.
The image is 24 GB; pulling it inside a resolve would turn a page load into a
half-hour download on a machine that may not even be the one serving models.

**Cache by image id, not by tag.** The pinned tag is
``dgx-vllm-eugr-nightly:latest`` and it moves. A cache keyed by the tag would
reintroduce exactly the staleness this exists to end -- the entry would still
be answering for the image that tag pointed at last week. Keyed by the id, a
moved tag is a cache miss and re-probes itself.

**Degrade, never raise.** No docker, no image, a timeout, a non-zero exit, an
unparseable answer: all of them are ``None`` and the caller keeps its static
table. This is the same contract as the fit gate's live-memory kwarg -- the
better number is used when it is there and its absence is never a refusal.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

#: Read vLLM's own model registry and print the servable set.
#:
#: The subtractions are the claims the raw registry would otherwise make
#: wrongly. Draft heads go -- ``Gemma4MTPModel`` is a speculator a real model
#: loads, not a server -- but they are *kept* rather than discarded, under
#: their own key: that set is the only evidence this project has for which
#: speculative methods the pinned image can actually load. A method the
#: checkpoint declares and the image cannot load is a launch that clears every
#: gate here and dies at load, which is the same failure the architecture list
#: exists to prevent. The transformers-backend wrappers go --
#: ``TransformersForCausalLM`` is an implementation vLLM picks, never a name
#: in a checkpoint's ``config.json``. Pooling-only models go -- embedding,
#: reward, classification -- but only those with no generative path, because
#: vLLM registers ``GlmForCausalLM`` and ``DeciLMForCausalLM`` in both places
#: and they chat.
#:
#: Anything vLLM has dropped is absent by construction, which matters as much
#: as the additions: ``MllamaForConditionalGeneration`` (Llama 3.2 Vision) is
#: in the static table and this image cannot load it.
#:
#: Two more dicts ride along for free: ``_PREVIOUSLY_SUPPORTED_MODELS`` (name
#: -> the last vLLM version that had it) and ``_OOT_SUPPORTED_MODELS`` (name ->
#: a plugin URL vLLM now points at instead). Neither costs anything beyond the
#: import already paid for the sets above -- no per-class inspection, no
#: subprocess -- and they are what let a refusal say *why* an architecture is
#: missing instead of just that it is: dropped in v0.10.2, or moved to
#: https://github.com/vllm-project/bart-plugin, rather than one dead-end
#: sentence for every miss.
_VLLM_SCRIPT = """
import json
import vllm
import vllm.model_executor.models.registry as r
from vllm.plugins import load_general_plugins
from vllm.model_executor.layers.quantization import QUANTIZATION_METHODS

load_general_plugins()

cat = lambda n: set(getattr(r, n, ()))
pooling = (cat("_EMBEDDING_MODELS") | cat("_REWARD_MODELS")
           | cat("_SEQUENCE_CLASSIFICATION_MODELS")
           | cat("_TOKEN_CLASSIFICATION_MODELS")
           | cat("_LATE_INTERACTION_MODELS"))
generative = cat("_TEXT_GENERATION_MODELS") | cat("_MULTIMODAL_MODELS")
speculators = cat("_SPECULATIVE_DECODING_MODELS")
servable = (set(r._VLLM_MODELS) - speculators
            - cat("_TRANSFORMERS_BACKEND_MODELS") - (pooling - generative))

def gguf_model_types():
    # {model_type: ggml name} for every base model_type whose GGUF weights
    # vllm-gguf-plugin can map, by running the plugin's own code: its config
    # parser accepts the type (a weights adapter claims it, or transformers has
    # a causal-LM class) and its weights adapter's build_name_map completes on
    # that type's default config, and vLLM's registry holds the type's
    # causal-LM class. The plugin keys on the BASE model's
    # model_type (it reads the --tokenizer repo's config), not the file's
    # ggml name: a Mistral GGUF says `llama` and dies as `mistral`. A name
    # lookup alone passed nemotron_h and qwen3_moe, whose maps fail. The
    # renames are build_name_map's (PLUGIN_REF 497542d1 in
    # docker/vllm-gguf.Dockerfile, whose build asserts these imports). None,
    # not {}, when they fail: unread is not "maps none".
    if "gguf" not in QUANTIZATION_METHODS:
        return {}
    try:
        import logging
        import warnings
        from types import SimpleNamespace
        import gguf
        from transformers import AutoConfig
        from transformers.models.auto.configuration_auto import CONFIG_MAPPING_NAMES
        from transformers.models.auto.modeling_auto import MODEL_FOR_CAUSAL_LM_MAPPING_NAMES as causal
        from vllm_gguf_plugin.weights_adapter import _ADAPTER_REGISTRY as adapters
        from vllm_gguf_plugin.weights_adapter import get_weights_adapter
        from vllm.model_executor.models import ModelRegistry
    except Exception:
        return None
    registry = set(ModelRegistry.get_supported_archs())
    warnings.filterwarnings("ignore")
    logging.disable(logging.WARNING)
    names = set(gguf.MODEL_ARCH_NAMES.values())
    renames = {"cohere": "command-r", "gemma3_text": "gemma3", "deepseek_v3": "deepseek2",
               "deepseek_v2": "deepseek2", "minimax_m2": "minimax-m2",
               "qwen2_moe": "qwen2moe", "qwen3_moe": "qwen3moe"}
    files = SimpleNamespace(primary_backbone=None, backbone=None, mm_proj=None, all_files=[])
    out = {}
    for mt in sorted(set(CONFIG_MAPPING_NAMES) | set(causal)):
        probe = SimpleNamespace(model_type=mt)
        adapted = any(_matches(c, probe) for c in adapters)
        if not adapted and mt not in causal:
            continue
        if mt in causal and causal[mt] not in registry:
            continue  # the class vLLM would load is not in this image
        ggml = next((c for c in (renames.get(mt, mt), mt.replace("_", "")) if c in names), None)
        if ggml is None:
            continue
        try:
            # At the type's own default depth: cut to 2 layers, DeepSeek-V3's
            # first three dense layers hid its experts, and Moonlight passed
            # a map its real config fails (breaker, 2026-12-10). Meta device,
            # so depth costs nothing; the whole probe runs in ~16 s.
            cfg = AutoConfig.for_model(mt)
            get_weights_adapter(cfg).build_name_map(
                files, SimpleNamespace(hf_config=cfg, trust_remote_code=False))
        except Exception:
            continue
        out[mt] = ggml
    return out


def config_types():
    # Every config model_type this image reads without the repository's own
    # Python: transformers' table and vLLM's own config classes. A model_type
    # in neither is read only through the repository's auto_map, which vLLM
    # runs only with --trust-remote-code (Phi-4-reasoning-vision's
    # `phi4-siglip`). None, not [], when unread.
    try:
        from transformers.models.auto.configuration_auto import CONFIG_MAPPING_NAMES
    except Exception:
        return None
    try:
        from vllm.transformers_utils.config import _CONFIG_REGISTRY
    except Exception:
        _CONFIG_REGISTRY = {}
    return sorted(set(CONFIG_MAPPING_NAMES) | set(_CONFIG_REGISTRY))


def _matches(cls, cfg):
    try:
        return bool(cls.matches(cfg))
    except Exception:
        return False


print("derate-imageprobe:" + json.dumps({
    "version": vllm.__version__,
    "architectures": sorted(servable),
    "speculators": sorted(speculators),
    "removed": dict(getattr(r, "_PREVIOUSLY_SUPPORTED_MODELS", {})),
    "out_of_tree": dict(getattr(r, "_OOT_SUPPORTED_MODELS", {})),
    "gguf": "gguf" in QUANTIZATION_METHODS,
    "gguf_model_types": gguf_model_types(),
    "config_types": config_types(),
}))
"""

#: SGLang's registry (`sglang.srt.models.registry.ModelRegistry.models`) is a
#: single flat dict, architecture name -> class, with none of vLLM's
#: `_EMBEDDING_MODELS` / `_SPECULATIVE_DECODING_MODELS` / etc. category sets to
#: subtract by. What "servable" means has to come from the class itself.
#:
#: The class's own name is not enough -- verified against a real image
#: (`scitrera/dgx-spark-sglang:0.5.12`) rather than assumed: `MistralModel` is
#: pooling-only (`class MistralModel(LlamaEmbeddingModel): pass`, in
#: `llama_embedding.py`) and its own name says nothing about that. So this
#: checks every name in the class's MRO, not just the leaf class -- an
#: embedding subclass inherits its ancestor's tell even when it drops the word
#: from its own name. One mixin present on that same image is a false
#: friend: `EmbeddingAccessMixin` sits on plainly generative classes too
#: (`Gemma3ForCausalLM`, `Gemma4ForConditionalGeneration`, ...) -- it is a
#: get/set-embeddings utility, not a pooling marker, and is ignored on purpose.
#:
#: Draft heads (Eagle/MTP/NextN/DraftModel in the name) and the four generic
#: `Transformers*` wrappers are excluded for the same reasons `_VLLM_SCRIPT`
#: excludes their vLLM equivalents: a draft head is never a checkpoint's own
#: declared architecture, and a backend wrapper is an implementation vLLM/SGLang
#: picks, not a name in `config.json`.
#:
#: This is a heuristic, not an exact read the way vLLM's category sets are --
#: SGLang exposes no equivalent of `_ModelInfo.is_text_generation_model` to ask
#: directly. A wrong classification here means the same bounded risk the static
#: tables already carry: a name added or kept on the strength of a guess,
#: correctable the same way -- watch a launch, fix the entry.
_SGLANG_SCRIPT = """
import json
import sglang
from sglang.srt.models.registry import ModelRegistry

SPECULATIVE_MARKERS = ("Eagle", "MTP", "NextN", "DraftModel")
POOLING_MARKERS = ("EmbeddingModel", "EmbeddingMixin", "ForRewardModel",
                    "ForSequenceClassification", "ForClassification", "PooledOutput")
BARE_BACKBONE_MARKERS = ("BertModel", "XLMRobertaModel", "CLIPModel", "Contriever", "VisionModel")
TRANSFORMERS_WRAPPERS = {
    "TransformersForCausalLM", "TransformersMoEForCausalLM",
    "TransformersMultiModalForCausalLM", "TransformersMultiModalMoEForCausalLM",
}
IGNORE_ANCESTORS = {"EmbeddingAccessMixin"}

def ancestor_names(cls):
    return {b.__name__ for b in cls.__mro__} - IGNORE_ANCESTORS

def is_servable(name, cls):
    if name in TRANSFORMERS_WRAPPERS:
        return False
    names = ancestor_names(cls) | {name}
    markers = SPECULATIVE_MARKERS + POOLING_MARKERS + BARE_BACKBONE_MARKERS
    return not any(marker in n for n in names for marker in markers)

servable = {
    name for name, cls in ModelRegistry.models.items()
    if isinstance(cls, type) and is_servable(name, cls)
}

# A checkpoint's declared name can be one SGLang rewrites at config load
# rather than registers: lmsysorg/sglang:qwen4 maps Qwen4MoeForConditionalGeneration
# (what RadixArk/Qwen4-35B-A3B-NVFP4 declares) to Qwen4ExpForConditionalGeneration.
# The alias counts when its target is servable, and only then.
try:
    from sglang.srt.configs import qwen4_exp
    aliases = dict(getattr(qwen4_exp, "_QWEN4_ARCHITECTURES", {}) or {})
except Exception:
    aliases = {}
servable |= {alias for alias, target in aliases.items() if target in servable}
servable = sorted(servable)
print("derate-imageprobe:" + json.dumps({
    "version": sglang.__version__,
    "architectures": servable,
}))
"""

#: Per-runtime introspection. `tts` has no script: it is derate's own server
#: and its support table is authored, not read out of somebody else's image.
SCRIPTS: dict[str, str] = {"vllm": _VLLM_SCRIPT, "sglang": _SGLANG_SCRIPT}

#: Images that answer wrongly without a device. SGLang skips every model file
#: that fails to import, and most need libcuda: 59 architectures of 178 were
#: listed without a GPU (dgx-spark-sglang:0.5.9-t5, 2026-12-16), so Qwen3 was refused.
NEEDS_GPU = frozenset({"sglang"})

#: The marker the script prints its JSON behind.
#:
#: It has to be findable in the middle of noise rather than assumed to be the
#: whole of stdout: vLLM writes INFO lines about Triton and CUDA on import,
#: before anything here gets to speak.
#:
#: Lower-case and hyphenated on purpose. Spelled in the shouting style this
#: project uses for environment variables, it was picked up by
#: `test_single_source`'s scan of the tree and reported as a variable nobody
#: had declared in `envspec.py`. It is a line prefix, not a variable, and it
#: should not read like one.
MARKER = "derate-imageprobe:"


@dataclass(frozen=True)
class ImageProbe:
    """What one runtime image says it can load."""

    runtime: str
    image: str
    image_id: str
    version: str
    architectures: frozenset[str]
    #: The speculator classes this image registers -- ``Gemma4MTPModel``,
    #: ``Gemma4DSparkModel`` and their siblings. Not servable models: they are
    #: draft heads a real model loads, and their presence is what makes
    #: offering a speculative method evidence rather than a claim.
    speculators: frozenset[str] = frozenset()
    #: Architecture -> the last vLLM version that had it, straight out of
    #: vLLM's own ``_PREVIOUSLY_SUPPORTED_MODELS``. Lets a refusal say "dropped
    #: in v0.10.2" instead of the same dead-end sentence as a name that was
    #: never supported at all.
    removed: dict[str, str] = field(default_factory=dict)
    #: Architecture -> a plugin URL vLLM points at instead, straight out of
    #: ``_OOT_SUPPORTED_MODELS``. Lets a refusal name the plugin rather than
    #: just say the architecture is missing.
    out_of_tree: dict[str, str] = field(default_factory=dict)
    #: Whether this image loads GGUF. vLLM removed its own loader
    #: (vllm-project/vllm#39583) and `gguf` is a quantization method only
    #: once vllm-gguf-plugin's register() has run, so the probe runs vLLM's
    #: own plugin loader first: a plugin that is installed and fails to
    #: import -- the first build of docker/vllm-gguf.Dockerfile -- reads False
    #: here, exactly as it would fail the launch.
    gguf: bool = False
    #: Base model_type -> the ggml name (`general.architecture`) of the GGUF
    #: vllm-gguf-plugin can map for it, each proved by running the plugin's
    #: own name map in the image (`gguf_model_types()` in the script). `gguf`
    #: says the format loads; this says which GGUFs. None when the script
    #: could not import the plugin: then no GGUF is offered on vLLM
    #: (`support._vllm_gguf_why_not`), rather than every one.
    gguf_model_types: dict[str, str] | None = None
    #: Every config `model_type` the image reads without the repository's own
    #: code (`config_types()` in the script). None when unread: then nothing
    #: is refused on it (`remote_config_refusal`).
    config_types: frozenset[str] | None = None

    @property
    def provenance(self) -> str:
        """`ghcr.io/...:latest (vLLM 0.28.1rc1.dev462)`, for a refusal to cite.

        A refusal names what to change, and "not in vllm's list" leaves the
        reader with nowhere to go. Naming the image and its version turns the
        same sentence into something checkable: pull a newer image, or read
        the model card again.
        """
        return f"{self.image} ({self.version})"

    def as_dict(self) -> dict:
        return {
            "runtime": self.runtime,
            "image": self.image,
            "image_id": self.image_id,
            "version": self.version,
            "architectures": sorted(self.architectures),
            "speculators": sorted(self.speculators),
            "removed": dict(self.removed),
            "out_of_tree": dict(self.out_of_tree),
            "gguf": self.gguf,
            "gguf_model_types": (
                None if self.gguf_model_types is None else dict(sorted(self.gguf_model_types.items()))
            ),
            "config_types": None if self.config_types is None else sorted(self.config_types),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ImageProbe":
        # `speculators`, `removed`, `out_of_tree`, `gguf` and
        # `gguf_model_types` are required, not
        # defaulted, and that is the point. The cache is keyed by image id, so
        # an entry written before one of these fields existed would otherwise
        # be served forever as "this image registers no speculators" / "vLLM
        # never dropped or moved anything" -- false for every vLLM build there
        # has ever been, and would silently withdraw evidence on a box that had
        # probed once already. A KeyError here is a cache miss in
        # `_read_cache`, which re-probes; that is the correct outcome.
        return cls(
            runtime=data["runtime"],
            image=data["image"],
            image_id=data["image_id"],
            version=data["version"],
            architectures=frozenset(data["architectures"]),
            speculators=frozenset(data["speculators"]),
            removed=dict(data["removed"]),
            out_of_tree=dict(data["out_of_tree"]),
            gguf=bool(data["gguf"]),
            gguf_model_types=_types(data["gguf_model_types"]),
            config_types=_names(data["config_types"]),
        )


def _run(args: list[str], timeout: float) -> str | None:
    """Stdout of *args*, or None for anything that went wrong.

    Every failure mode of shelling out to docker collapses here: the binary
    is not installed, the daemon is not running, the user is not in the
    group, the image is absent, the container died. None of them is worth
    distinguishing at the call site -- they all mean "no better answer than
    the static table" -- and none of them may propagate.
    """
    try:
        done = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def image_id(image: str, *, docker: str = "docker", timeout: float = 30.0) -> str | None:
    """The local image's content id, or None when it is not on this machine.

    This is also the "do we probe at all" gate. It never pulls: ``inspect``
    fails on a missing image rather than fetching it, which is the whole
    point on a coordinator that may not be the machine that serves models.
    """
    out = _run([docker, "image", "inspect", "--format", "{{.Id}}", image], timeout)
    if out is None:
        return None
    line = out.strip().splitlines()[0].strip() if out.strip() else ""
    return line or None


def _cache_path(cache_dir: Path, runtime: str, ident: str) -> Path:
    # The script is part of the key: the same image asked a different
    # question is a different answer, and a cache keyed by image id alone
    # kept serving the pre-alias SGLang registry after the script learned
    # Qwen4's config-time rename. Asked with a GPU is another question too.
    asked = SCRIPTS.get(runtime, "") + ("\n# with a GPU" if runtime in NEEDS_GPU else "")
    script = hashlib.sha256(asked.encode()).hexdigest()[:12]
    return cache_dir / f"{runtime}-{ident.replace(':', '-')}-{script}.json"


def probe(
    runtime: str,
    image: str,
    *,
    cache_dir: Path | None = None,
    docker: str = "docker",
    timeout: float = 300.0,
) -> ImageProbe | None:
    """What *image* can load, from the image itself. None when it cannot be asked.

    Cached under *cache_dir* by image id, so this costs one container start
    the first time a given image is seen and nothing afterwards. A moved tag
    changes the id and re-probes; that is the whole reason the id is the key.
    """
    script = SCRIPTS.get(runtime)
    if script is None:
        return None

    ident = image_id(image, docker=docker, timeout=min(timeout, 30.0))
    if ident is None:
        return None

    if cache_dir is not None:
        hit = _read_cache(_cache_path(cache_dir, runtime, ident))
        if hit is not None:
            return hit

    out = _run(
        [docker, "run", "--rm", *(["--gpus", "all"] if runtime in NEEDS_GPU else []),
         "--entrypoint", "python3", image, "-c", script],
        timeout,
    )
    if out is None:
        return None

    found = parse(runtime, image, ident, out)
    if found is not None and cache_dir is not None:
        _write_cache(_cache_path(cache_dir, runtime, ident), found)
    return found


def parse(runtime: str, image: str, image_id: str, stdout: str) -> ImageProbe | None:
    """The probe in *stdout* -- the one ``derate-imageprobe:`` line a
    ``SCRIPTS`` entry prints -- or None when it is not there, is not JSON, or
    names no architecture. The same reader for the subprocess above and for
    the agent's ``POST /agent/images/probe`` answer (`Drate_infrince/pinjob.py`)."""
    payload = None
    for line in stdout.splitlines():
        if line.startswith(MARKER):
            try:
                payload = json.loads(line[len(MARKER):])
            except ValueError:
                return None
            break
    if not payload or not payload.get("architectures"):
        return None
    return ImageProbe(
        runtime=runtime,
        image=image,
        image_id=image_id,
        version=str(payload.get("version") or "unknown"),
        architectures=frozenset(payload["architectures"]),
        # Not part of the "did the script answer at all" guard above, unlike
        # `architectures`: an image that registers no speculator classes is a
        # coherent answer, and treating it as a failed probe would throw away a
        # perfectly good architecture list with it. Same for `removed` and
        # `out_of_tree` being empty -- a future vLLM that has dropped nothing
        # is a coherent answer too.
        speculators=frozenset(payload.get("speculators") or ()),
        removed=dict(payload.get("removed") or {}),
        out_of_tree=dict(payload.get("out_of_tree") or {}),
        gguf=bool(payload.get("gguf")),
        gguf_model_types=_types(payload.get("gguf_model_types")),
        config_types=_names(payload.get("config_types")),
    )


def _types(value) -> dict[str, str] | None:
    """The plugin's model_type map, keeping unread (None) apart from empty."""
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else None


def _names(value) -> frozenset[str] | None:
    """A list of names, keeping unread (None) apart from empty."""
    return frozenset(str(v) for v in value) if isinstance(value, list) else None


def _read_cache(path: Path) -> ImageProbe | None:
    try:
        return ImageProbe.from_dict(json.loads(path.read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache(path: Path, found: ImageProbe) -> None:
    """Best effort. An unwritable cache costs a container start, not a probe."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(found.as_dict(), indent=2))
        os.replace(tmp, path)
    except OSError:
        pass


def remote_config_refusal(
    found: ImageProbe | None, model_type: str, remote_config: bool, trust_remote_code: bool
) -> str | None:
    """Why the vLLM image *found* describes cannot read this config without
    the repository's code, or None.

    A config whose `model_type` the image knows nowhere (neither transformers
    nor vLLM's own config classes) is read only through the repository's
    `auto_map`, and vLLM runs that only with --trust-remote-code: without it
    `microsoft/Phi-4-reasoning-vision-15B` (`phi4-siglip`) planned as servable
    and died in ModelConfig. *remote_config* is that `auto_map` naming
    `AutoConfig`; without it there is no such code to trust. Unread (no probe, or a probe without the list)
    refuses nothing.
    """
    if trust_remote_code or not remote_config or not model_type:
        return None
    known = getattr(found, "config_types", None) if found is not None else None
    if not known or model_type in known:
        return None
    return (
        f"Its config type `{model_type}` is defined only in the repository's own "
        f"Python, which {found.provenance} runs only with trust_remote_code. Turn "
        "on trust remote code to launch it; that executes the repository's code "
        "on the serving machine."
    )
