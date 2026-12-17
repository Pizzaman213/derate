"""The wire shape of one container start, and the grammar it is checked against.

A ``WorkloadStart`` is what the coordinator posts to a node agent
(``POST /agent/workloads``) and what ``container.py`` turns into a
``docker create``. It names the image, the command and the environment and
nothing about the machine: the node adds its own cache path, uid and
InfiniBand device when it builds the container, so the same start renders
correctly on a Spark and on a Pi.

Every field is validated when the object is built, so a start that exists is
a start the node can act on; ``from_dict`` is the same check over a decoded
request body, and each refusal is a ``ValueError`` naming the field.

Labels are derived from the fields and never sent: a label is how the node
finds its own containers again (``docker events --filter``, ``docker ps``) and
a caller that could set them could make one deployment's container look like
another's.

A ``LaunchContext`` is the other end: everything the coordinator decided
about one launch, frozen, and ``render(ctx, rank)`` turns it into the
``WorkloadStart`` for one rank by asking the engine's own
``engines/<name>/command.py`` for its argv and env. ``check_context`` is
every pre-check the old recipe synthesis ran, with the same sentences, so a
refusal reads the same whichever launcher produced it.

The grammars (``_COMMAND_SAFE``, ``_EXTRA_ARG_SAFE``, ``IMAGE_REF_RE``) live
here because this is the module that builds the argv they protect. They were
written for a command that ran under ``bash -c``; there is no shell any more,
every token is handed to ``docker create`` as its own argv element, and the
allowlists stay because a model id or a flag that is not made of the
characters a model id or a flag is made of is a typo or an attack either way.
"""

from __future__ import annotations

import importlib
import logging
import re
import unicodedata
from dataclasses import asdict, dataclass
from types import ModuleType
from typing import Sequence

from backend.contracts import EngineOptions, ModelShape, ParallelismPlan, SpeculativeSpec

from .engines import SUPPORTED, EngineSpec

log = logging.getLogger(__name__)

#: The one label every module filters on. ``io.derate.app`` is the apps
#: runner's and is deliberately a different key: an app is not a workload.
LABEL_WORKLOAD = "io.derate.workload"
LABEL_DEPLOYMENT = "io.derate.deployment"
LABEL_RANK = "io.derate.rank"
LABEL_ENGINE = "io.derate.engine"
LABEL_ENGINE_VERSION = "io.derate.engine_version"
LABEL_EPHEMERAL = "io.derate.ephemeral"

#: An env value the node replaces with the name of the interface that carries
#: its own address (``host.local_interface_for``): NCCL's bootstrap interface
#: is a fact about the machine, not the plan.
IFACE_SENTINEL = "${DERATE_NODE_IFACE}"

WORKLOAD_ID_RE = re.compile(r"^dw-[0-9a-f]{12}$")
#: An environment variable name as the engines spell theirs. Not
#: ``apps/spec.py::ENV_NAME_RE``, whose grammar is an app definition's.
ENGINE_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
SHM_SIZE_RE = re.compile(r"^[0-9]+[kmg]$")
ENGINE_VERSION_MAX = 64
PORT_MIN, PORT_MAX = 1024, 65535
#: What ``GET /agent/workloads/{id}`` reports for a rank that is still up.
RUNNING_STATES: tuple[str, ...] = ("created", "running")

#: A resolved HuggingFace commit. Anything else (a branch, a tag, an empty
#: string from a resolver that had no sha) is not a pin and is not emitted.
_REVISION_SHA = re.compile(r"[0-9a-f]{40}")


# --------------------------------------------------------------------------
# The grammars (M-22). Allowlists, every one of them: the blocklist for
# anything that reaches a command line is unbounded.
# --------------------------------------------------------------------------

#: Anything interpolated into the command must match this grammar, which
#: covers every real HuggingFace id including a quant tag
#: (``TheBloke/Llama-2-7B-Chat-GGUF:Q4_K_M``) *and* a local model -- the
#: resolver also accepts a local directory or a local ``.gguf`` file and hands
#: its (possibly absolute, possibly ``~``-relative) path straight through as
#: ``model_id`` -- while still admitting nothing a shell reads as syntax. The
#: leading-character class is wider than the "rest of the string" class only
#: to the extent real paths need (``/``, ``.``, ``~``); it does not add any
#: character the body class did not already allow elsewhere in the string.
_COMMAND_SAFE = re.compile(r"\A[A-Za-z0-9/.~][A-Za-z0-9._:/~-]*\Z")

# Path-like forms (~/x, ./x, ../x, /x) are legitimate model locations, but the
# bare spellings are hazards on their own: "~" is a shell home and a YAML null,
# and "." / ".." name no model at all -- they only ever appear in an attack or
# a typo, so refuse them outright.
_COMMAND_BARE_REJECTS = frozenset({"~", ".", ".."})


def _check_command_safe(value: str, field: str) -> None:
    """Reject a string that is not safe to substitute into the launch command."""
    if value in _COMMAND_BARE_REJECTS or not _COMMAND_SAFE.match(value):
        raise ValueError(
            "%s is not safe to substitute into the launch command: %r. "
            "Expected letters, digits, and . _ - : / ~ only, starting with a "
            "letter, digit, / . or ~ (and never a bare ~, . or ..)." % (field, value)
        )


def _check_text_safe(value: str, field: str) -> None:
    """The control-character rule that was ``recipes._check_yaml_safe``'s.

    No shell and no YAML reads these values any more, but an identifier with
    a newline or a NUL in it is still not an identifier, and the refusal
    should name that rather than fall through to the grammar's generic one.
    """
    if not value:
        raise ValueError("%s must not be empty" % field)
    if "\n" in value or "\r" in value:
        raise ValueError("%s contains a newline: %r" % (field, value))
    if any(unicodedata.category(ch) == "Cc" for ch in value):
        raise ValueError("%s contains a control character: %r" % (field, value))


#: Extra-arg tokens are not identifiers -- they are the caller's own runtime
#: flags (``--quantization``, ``modelopt_fp4``, a ``--flag=value`` pair) -- so
#: this grammar is wider than _COMMAND_SAFE's (it admits a leading ``-``/``--``
#: and an ``=``) but the reason for it is identical.
_EXTRA_ARG_SAFE = re.compile(r"\A-{0,2}[A-Za-z0-9_./~][A-Za-z0-9_.:/~=,+-]*\Z")


#: Flags never taken as free text, each with the rest of its refusal. Matched
#: as the engine's parser reads them: vLLM rewrites ``--foo_bar`` to
#: ``--foo-bar``, and argparse takes an unambiguous abbreviation
#: (``--trust-remote``).
_BANNED_FLAGS = {
    "--trust-remote-code": "is not taken as free text; set the deployment's "
    "trust_remote_code field instead, so the launch record says the operator "
    "opted in to the repo's code",
    # These import Python from a path at startup, bypassing that opt-in (R-1).
    **dict.fromkeys(
        ("--tool-parser-plugin", "--reasoning-parser-plugin", "--middleware"),
        "loads Python from a path; it is not taken as free text — set "
        "trust_remote_code if the repository's own code is wanted",
    ),
    # The fit gate does not read free text, so it charged the card for weights
    # the engine had moved to host memory, and never checked the host.
    **dict.fromkeys(
        ("--cpu-offload-gb", "--cpu-offload-params"),
        "is not taken as free text, which the fit check does not read. On vLLM set "
        "engine_options.cpu_offload_gb (and cpu_offload_experts); no other engine's "
        "offloading can be priced yet",
    ),
    **dict.fromkeys(
        # The last is how vLLM spells the first two underneath.
        ("--kv-offloading-size", "--kv-offloading-backend", "--kv-transfer-config"),
        "is not taken as free text; on vLLM set engine_options.kv_offload_gb, so the "
        "fit check counts the machine's own memory it offloads to",
    ),
    **dict.fromkeys(
        ("--offload-group-size", "--offload-num-in-group", "--offload-prefetch-step",
         "--offload-params", "--offload-backend"),
        "offloads layers in a way the fit check cannot price; on vLLM set "
        "engine_options.cpu_offload_gb instead",
    ),
    "--config": "reads more flags from a file, past every check here; write them out",
}
#: A real flag that prefixes a banned one names itself: argparse prefers an
#: exact match over an abbreviation. The last two are llama.cpp's.
_REAL_PREFIXES = frozenset({"--reasoning-parser", "--reasoning", "--kv-offload"})


def _check_extra_arg_safe(token: str, index: int, field: str) -> None:
    if not token or not _EXTRA_ARG_SAFE.match(token):
        raise ValueError(
            "%s[%d] is not safe to substitute into the launch "
            "command: %r. Expected an optional leading - or --, then "
            "letters, digits, and . _ - : / ~ = , + only." % (field, index, token)
        )


def check_extra_args_safe(extra_args: Sequence[str], field: str = "extra_args") -> None:
    """Run the M-22 check on every caller-supplied CLI token.

    Called both by ``check_context`` and by ``DeploymentManager.launch()``
    before any record exists, so the two call sites can never drift on what
    "safe" means. The same grammar covers *extra_args* (appended after the
    generated command) and *custom_command* (replaces it); *field* only
    changes which name an error names.
    """
    for index, token in enumerate(extra_args):
        _check_extra_arg_safe(token, index, field)
        # vLLM also reads ``--json-flag.key value``.
        name = token.split("=", 1)[0].split(".", 1)[0].replace("_", "-").lower()
        if not name.startswith("--") or name == "--" or name in _REAL_PREFIXES:
            continue
        for flag, why in _BANNED_FLAGS.items():
            if flag.startswith(name):
                alone = "; a custom command cannot carry it" if field == "custom_command" else ""
                raise ValueError(f"{field}[{index}]: {flag} {why}{alone}")


#: A registry reference, which needs ``/`` for the path, one ``:`` for a tag,
#: another for a registry port, and ``@sha256:`` for a digest pin -- the one
#: form worth pinning and the one no other grammar here admits. Only
#: ``sha256`` digests: the only algorithm anything in this estate produces,
#: and a grammar is easier to widen later than to narrow once somebody
#: depends on it. The one image grammar: ``check_image_safe`` is this regex
#: with the sentence, and every route and store that takes a reference
#: (``workloads_api``, ``engines_api``, ``imagejobs``, ``catalog``) asks it.
IMAGE_REF_RE = re.compile(
    r"\A"
    r"[A-Za-z0-9][A-Za-z0-9._-]*"          # host, or the first path component
    r"(?::[0-9]+)?"                        # a registry port, never a tag here
    r"(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*"    # the rest of the repository path
    r"(?::[A-Za-z0-9_][A-Za-z0-9._-]*)?"   # optional tag
    r"(?:@sha256:[A-Fa-f0-9]{64})?"        # optional digest pin
    r"\Z"
)


def check_image_safe(image: str | None, field: str = "image") -> None:
    """Run the M-22 check on a caller-supplied container image reference.

    ``None`` and ``""`` are not refusals -- both mean "the engine's own
    default image". Only a non-empty string that is not a registry reference
    is refused, and the refusal names the expected shape rather than letting
    a typo surface as a docker error forty seconds into a launch.
    """
    if not image:
        return
    _check_text_safe(image, field)
    if not IMAGE_REF_RE.match(image):
        raise ValueError(
            "%s is not a container image reference: %r. Expected "
            "[registry[:port]/]repository[:tag][@sha256:<64 hex>], using "
            "letters, digits, and . _ - / only." % (field, image)
        )


def check_identifiers(model_id: str, served_name: str) -> None:
    """Run every M-22 safety check on the two identifiers that reach the
    command line.

    ``check_context`` calls this itself. It is also exposed so
    ``DeploymentManager.launch`` can run the identical check synchronously --
    before a LAUNCHING record or launch worker thread ever exists -- rather
    than only discovering a hostile model_id or served_name when the worker
    renders the command and flips the record to FAILED after the fact.
    """
    _check_text_safe(model_id, "model_id")
    _check_text_safe(served_name, "served_name")
    _check_command_safe(model_id, "model_id")
    _check_command_safe(served_name, "served_name")


def _str(data: dict, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string.")
    return value


def _bool(data: dict, key: str) -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false.")
    return value


def _int(value: object, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer.")
    return value


@dataclass(frozen=True)
class WorkloadStart:
    workload_id: str
    deployment_id: str
    rank: int
    engine: str
    engine_version: str
    image: str
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()
    gpu_ids: tuple[int, ...] | None = None
    needs_gpu: bool = True
    shm_size: str = "32g"
    mount_hf_cache: bool = True
    port: int | None = None
    path_env: str | None = None
    #: Keep the container only until DELETE; never adopt or reap it as a
    #: deployment. Link calibration and the harness's ``--direct`` mode.
    ephemeral: bool = False

    def __post_init__(self) -> None:
        if not WORKLOAD_ID_RE.match(self.workload_id):
            raise ValueError(
                f"workload_id {self.workload_id!r} is not dw- followed by twelve hex digits."
            )
        # The one sanitiser every per-deployment file goes through. Imported
        # here rather than at the top: `backend.models.deploy` loads the whole
        # launcher behind it, and this module runs on every worker.
        from backend.models.deploy.store import safe_deployment_id

        try:
            file_safe = safe_deployment_id(self.deployment_id) == self.deployment_id
        except ValueError:
            file_safe = False
        if not file_safe:
            raise ValueError(
                f"deployment_id {self.deployment_id!r} is not a file-safe id "
                "([A-Za-z0-9_-], at least one character)."
            )
        if self.rank < 0:
            raise ValueError(f"rank must be 0 or more, not {self.rank}.")
        if self.engine and self.engine not in SUPPORTED:
            raise ValueError(
                f"engine {self.engine!r} is not one of {', '.join(SUPPORTED)}, "
                "or empty for an ephemeral workload."
            )
        if self.engine_version:
            _check_text_safe(self.engine_version, "engine_version")
        if len(self.engine_version) > ENGINE_VERSION_MAX:
            raise ValueError(
                f"engine_version must be at most {ENGINE_VERSION_MAX} characters."
            )
        if not self.image:
            raise ValueError("image must name the container image to run.")
        check_image_safe(self.image)
        if not self.argv:
            raise ValueError("argv must name the command to run.")
        for token in self.argv:
            if not token or "\0" in token or "\n" in token:
                raise ValueError("every argv token must be non-empty with no NUL or newline.")
        for name, value in self.env:
            if not ENGINE_ENV_NAME_RE.match(name):
                raise ValueError(
                    f"env name {name!r} must be upper-case letters, digits and underscores."
                )
            if any(c in value for c in "\n\r\0"):
                raise ValueError(f"env {name} has a line break or NUL in its value.")
        if self.gpu_ids is not None:
            for gpu in self.gpu_ids:
                if gpu < 0:
                    raise ValueError(f"gpu_ids must be 0 or more, not {gpu}.")
        if not SHM_SIZE_RE.match(self.shm_size):
            raise ValueError(f"shm_size {self.shm_size!r} is not <digits>k, m or g.")
        if self.port is not None and not PORT_MIN <= self.port <= PORT_MAX:
            raise ValueError(f"port must be between {PORT_MIN} and {PORT_MAX}, not {self.port}.")
        if self.path_env is not None and (
            not self.path_env or any(c in self.path_env for c in "\n\r\0")
        ):
            raise ValueError("path_env must be a non-empty PATH value with no line break.")

    def labels(self) -> list[tuple[str, str]]:
        """The container's labels, in the order they are rendered."""
        out = [
            (LABEL_WORKLOAD, self.workload_id),
            (LABEL_DEPLOYMENT, self.deployment_id),
            (LABEL_RANK, str(self.rank)),
            (LABEL_ENGINE, self.engine),
            (LABEL_ENGINE_VERSION, self.engine_version),
        ]
        if self.ephemeral:
            out.append((LABEL_EPHEMERAL, "1"))
        return out

    def to_dict(self) -> dict:
        data = asdict(self)
        data["argv"] = list(self.argv)
        data["env"] = [[k, v] for k, v in self.env]
        data["gpu_ids"] = None if self.gpu_ids is None else list(self.gpu_ids)
        return data

    @classmethod
    def from_dict(cls, data: object) -> "WorkloadStart":
        """A decoded request body, checked field by field. ``ValueError``."""
        if not isinstance(data, dict):
            raise ValueError("the body must be a JSON object.")
        argv = data.get("argv")
        if not isinstance(argv, list) or not all(isinstance(t, str) for t in argv):
            raise ValueError("argv must be a list of strings.")
        env = data.get("env", [])
        if not isinstance(env, list) or not all(
            isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(x, str) for x in p)
            for p in env
        ):
            raise ValueError("env must be a list of [name, value] string pairs.")
        gpu_ids = data.get("gpu_ids")
        if gpu_ids is not None:
            if not isinstance(gpu_ids, list):
                raise ValueError("gpu_ids must be a list of integers or null.")
            gpu_ids = tuple(_int(g, "gpu_ids") for g in gpu_ids)
        port = data.get("port")
        path_env = data.get("path_env")
        if path_env is not None and not isinstance(path_env, str):
            raise ValueError("path_env must be a string or null.")
        return cls(
            workload_id=_str(data, "workload_id"),
            deployment_id=_str(data, "deployment_id"),
            rank=_int(data.get("rank"), "rank"),
            engine=_str(data, "engine") if "engine" in data else "",
            engine_version=_str(data, "engine_version") if "engine_version" in data else "",
            image=_str(data, "image"),
            argv=tuple(argv),
            env=tuple((k, v) for k, v in env),
            gpu_ids=gpu_ids,
            needs_gpu=_bool(data, "needs_gpu") if "needs_gpu" in data else True,
            shm_size=_str(data, "shm_size") if "shm_size" in data else "32g",
            mount_hf_cache=_bool(data, "mount_hf_cache") if "mount_hf_cache" in data else True,
            port=None if port is None else _int(port, "port"),
            path_env=path_env,
            ephemeral=_bool(data, "ephemeral") if "ephemeral" in data else False,
        )


# --------------------------------------------------------------------------
# The coordinator's side: what was decided about a launch, and the rank's
# start rendered from it.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Rendezvous:
    """Where the ranks of a multi-node launch find each other.

    ``master_addr``/``master_port`` is torch's (or SGLang's) distributed
    init point on the first node of each replica; ``dp_address``/
    ``dp_rpc_port`` is vLLM's data-parallel coordinator on the first node of
    the whole launch. Both ports are allocated by the head node
    (``GET /agent/ports/free``), never guessed here.
    """

    master_addr: str
    master_port: int
    dp_address: str
    dp_rpc_port: int


@dataclass(frozen=True)
class LaunchContext:
    """Everything one launch decided, frozen, and nothing about any machine
    beyond the hosts the plan named.

    Field for field the keyword arguments ``recipes.synthesize`` took, plus
    what the launcher adds before rendering: the image and engine version it
    chose, the hosts, the rendezvous ports, the GGUF's container path once
    the weights job has answered where it is, and the ids the start is
    labelled with.
    """

    shape: ModelShape
    plan: ParallelismPlan
    engine: EngineSpec
    context_length: int
    max_concurrent_seqs: int
    served_name: str
    port: int
    gpu_memory_utilization: float
    kv_cache_memory_bytes: int | None = None
    speculative: SpeculativeSpec | None = None
    extra_args: tuple[str, ...] = ()
    custom_command: tuple[str, ...] = ()
    enforce_eager: bool = False
    cudagraph_capture_sizes: tuple[int, ...] | None = None
    kv_dtype: str | None = None
    quantization: str | None = None
    nccl_env: tuple[tuple[str, str], ...] = ()
    runtime_api_key: str | None = None
    revision: str | None = None
    speculative_tokens: int = 0
    trust_remote_code: bool = False
    engine_options: EngineOptions = EngineOptions()
    original_window: int | None = None
    image: str = ""
    #: Where ``image`` came from (``images.SOURCES``: env, pin, catalog,
    #: default, or the caller's own). ``"pin"`` is the one that carries a
    #: promise -- the build was verified -- and is what ``prepare_node`` holds
    #: a node's copy of the tag to.
    image_source: str = ""
    engine_version: str = ""
    hosts: tuple[str, ...] = ()
    rendezvous: Rendezvous | None = None
    #: Set for a GGUF after the weights job answers ``path``: the ``-m``
    #: value llama-server reads, inside the container's cache mount.
    model_path_in_container: str | None = None
    #: (function, where its own file is) for everything turned on that loads
    #: one (``engines/functions.py::files``), set at the same moment.
    function_paths: tuple[tuple[str, str], ...] = ()
    #: Qwen4 on a discrete card: the n-gram PLE tables stay off the device,
    #: which is what the fit gate assumed when it left them off the card's
    #: bill (``fit/calculator.device_weight_bytes``). vLLM reads them from the
    #: checkpoint (``--engram-config {"disk_offload": true}``: its pinned-RAM
    #: default did not fit a 30 GB host); SGLang keeps them in pinned host RAM
    #: (``--ple-offload-embedding``). Set by the launcher from the head node's
    #: device class; never by an operator.
    engram_disk_offload: bool = False
    deployment_id: str = ""
    workload_id: str = ""

    @property
    def pinned_revision(self) -> str | None:
        """The revision to emit: a resolved 40-hex commit, or None.

        A branch, a tag or a short sha is not a pin. It is dropped (with a
        warning, in ``render``) rather than refused, exactly as the recipe
        synthesis did: an unpinned launch is a worse record, not a bad one.
        """
        if self.revision is not None and _REVISION_SHA.fullmatch(self.revision):
            return self.revision
        return None


def check_context(ctx: LaunchContext) -> None:
    """Every pre-check the recipe synthesis ran, with the same sentences.

    ``ValueError`` names what is wrong. Nothing here touches a machine, so
    the manager can run it synchronously before a record exists and the
    launch worker can run it again before a container does, and the two
    cannot disagree.
    """
    # Both grammars, on the two identifiers that reach the command line
    # (served_name may just be default_served_name(shape), i.e. still derived
    # from model_id).
    check_identifiers(ctx.shape.model_id, ctx.served_name)
    if ctx.model_path_in_container is not None:
        _check_command_safe(ctx.model_path_in_container, "model_path_in_container")
    for name, path in ctx.function_paths:
        _check_command_safe(path, f"the file of {name}")
    # extra_args and custom_command are caller-supplied CLI tokens that reach
    # the command directly. They are alternatives, not a pair -- one appends
    # to the generated command, the other replaces it, and sending both would
    # leave it ambiguous which the operator actually meant.
    check_extra_args_safe(ctx.extra_args)
    check_extra_args_safe(ctx.custom_command, field="custom_command")
    if ctx.extra_args and ctx.custom_command:
        raise ValueError(
            "extra_args and custom_command are mutually exclusive: extra_args "
            "appends to the generated serve command, custom_command replaces "
            "it, and a request cannot mean both at once"
        )
    if ctx.enforce_eager and ctx.cudagraph_capture_sizes:
        raise ValueError(
            "enforce_eager and cudagraph_capture_sizes are mutually exclusive: "
            "enforce_eager disables CUDA graph capture entirely, leaving "
            "nothing for a trimmed capture list to apply to"
        )
    # Deferred: flags.py imports this module's grammar for
    # render_speculative_config, and a module-scope import either way would
    # be a cycle.
    from . import flags

    if (refusal := flags.own_flags_refusal(ctx.engine.name, ctx.extra_args, ctx.custom_command)) is not None:
        raise ValueError(refusal)
    if ctx.custom_command and flags.engine_options_set_fields(ctx.engine_options):
        raise ValueError(
            "engine options and a custom command can't be combined: the "
            "custom command replaces every derived flag."
        )
    if not ctx.custom_command:
        # `env` rides the NCCL path, which refuses on its own terms with the
        # world size in hand; here only the per-engine flag support is asked.
        import dataclasses

        refusal = flags.engine_options_refusal(
            dataclasses.replace(ctx.engine_options, env=()), ctx.engine.name,
            model_id=ctx.shape.model_id, sessions=ctx.max_concurrent_seqs,
        )
        if refusal is not None:
            raise ValueError(refusal)
    if not ctx.image:
        raise ValueError("image must name the container image this launch runs")
    check_image_safe(ctx.image, "container image")
    if ctx.runtime_api_key is not None:
        # Minted by the manager, never from a request -- but it lands in the
        # env and (sglang) in the command, so it is held to both grammars.
        _check_text_safe(ctx.runtime_api_key, "runtime_api_key")
        _check_command_safe(ctx.runtime_api_key, "runtime_api_key")


#: One module per engine, ``engines/<name>/command.py``, resolved on first
#: use and kept: ``argv(ctx, rank)``, ``env(ctx, rank)`` and
#: ``RENDERED_FLAGS``. Resolved lazily rather than at import because each of
#: those modules imports this one for ``LaunchContext``.
_ENGINE_MODULES: dict[str, ModuleType] = {}


def engine_module(name: str) -> ModuleType:
    """The ``engines/<name>/command.py`` module for one engine."""
    module = _ENGINE_MODULES.get(name)
    if module is None:
        if name not in SUPPORTED:
            raise ValueError(f"unknown runtime {name!r}; choose one of {', '.join(SUPPORTED)}")
        module = importlib.import_module(f"{__package__}.engines.{name}.command")
        _ENGINE_MODULES[name] = module
    return module


def render(ctx: LaunchContext, rank: int) -> WorkloadStart:
    """The start for one rank of *ctx*: the engine's argv and env, the
    container defaults off its spec, the cache mounted, the plan's GPU set,
    and the port on rank 0 only (the other ranks bind nothing a client
    reaches). ``check_context`` runs first."""
    check_context(ctx)
    if ctx.revision is not None and ctx.pinned_revision is None:
        log.warning(
            "unpinned: resolver had no sha for %s (got %r); remote code runs "
            "at whatever the repo's default branch is at load",
            ctx.shape.model_id,
            ctx.revision,
        )
    elif ctx.revision is None:
        log.warning("unpinned: resolver had no sha for %s", ctx.shape.model_id)
    module = engine_module(ctx.engine.name)
    container = ctx.engine.container
    return WorkloadStart(
        workload_id=ctx.workload_id,
        deployment_id=ctx.deployment_id,
        rank=rank,
        engine=ctx.engine.name,
        engine_version=ctx.engine_version,
        image=ctx.image,
        argv=tuple(module.argv(ctx, rank)),
        env=tuple(sorted(module.env(ctx, rank).items())),
        gpu_ids=ctx.plan.gpu_ids or None,
        needs_gpu=container.needs_gpu,
        shm_size=container.shm_size,
        mount_hf_cache=True,
        port=ctx.port if rank == 0 else None,
        path_env=container.path_env,
        ephemeral=False,
    )
