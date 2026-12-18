"""What one inference engine declares about itself.

Standard library and ``contracts`` only, by rule. See this package's
``__init__`` for why: anything imported from ``backend.models.deploy`` drags
the launcher in.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from backend.contracts.deployment import EngineOptions

from .functions import EngineFunction, ProvedFunction

#: Every typed ``EngineOptions`` field name -- what an engine that takes all of
#: them (vLLM) declares as ``engine_options_supported``. Not ``functions``, which
#: are each engine's own (``EngineSpec.functions``).
ALL_ENGINE_OPTIONS: frozenset[str] = frozenset(
    f.name for f in dataclasses.fields(EngineOptions) if f.name != "functions"
)



#: The one host directory a launched container can write to that outlives it.
#:
#: `container.py` binds exactly one host path into a model container: the
#: node's HuggingFace cache at `/cache/huggingface`, owned by the cache's own
#: uid, with `HOME=/tmp`. That mount is the whole set of persistent, writable
#: paths available to an engine, so anything that must outlive one launch is
#: pointed under it. A sibling of `hub/` rather than anything inside it:
#: registry/modelcache.py measures and deletes by walking `hub/models--*`, so
#: a directory beside it is invisible to the storage screen's repository
#: accounting rather than counted as weights.
RUNTIME_CACHE_DIR = "/cache/huggingface/derate-runtime-cache"


@dataclass(frozen=True)
class Markers:
    """The literal lines THIS engine prints, which `deploy/progress.py`
    classifies a container log by. Substrings, matched anywhere in a line.

    Every entry is a line a program printed on a real launch, cited at the
    engine that owns it. An unrecognised line changes nothing; the newest
    matching line is the current phase; a `fatal` line wins over any progress
    line in the same text, wherever it sits. "Looks like an error" is not the
    bar for `fatal` -- "this line means the process is on its way out" is,
    because a marker there ends the launch.
    """

    #: The checkpoint is being read onto the device.
    loading: tuple[str, ...] = ()
    #: Loading finished; the engine is compiling, capturing, profiling or
    #: binding its port. A line announcing that loading FINISHED belongs here.
    starting: tuple[str, ...] = ()
    #: The engine announcing its own death.
    fatal: tuple[str, ...] = ()
    #: A regex whose two groups are the engine counting its own shards
    #: (`5/11`), or None for an engine that prints no count. The only
    #: `fraction` a launch ever reports comes from here.
    shards_re: str | None = None


@dataclass(frozen=True)
class MultiNode:
    """How this engine joins one model across several machines.

    `kind` names the rendezvous the engine's `command.argv` renders:
    `torch-nnodes` (vLLM: `--nnodes/--node-rank/--master-addr/--master-port`,
    `--headless` off the head) or `sglang-dist` (`--nnodes/--node-rank/
    --dist-init-addr`). `env` is set on every rank of a multi-node launch.
    """

    kind: str
    env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ContainerDefaults:
    """What the container around this engine needs that the plan does not say."""

    #: `--shm-size`. CUDA engines fork workers that share tensors over /dev/shm.
    shm_size: str = "32g"
    #: Whether the container gets `--gpus`. False for a host-memory engine, and
    #: on a machine with no NVIDIA runtime that is the difference between a
    #: start and a `docker create` that fails outright.
    needs_gpu: bool = True
    #: A `PATH` to set in the container, for an image whose binary is not on
    #: its own PATH once the ENTRYPOINT is replaced. None keeps the image's.
    path_env: str | None = None

@dataclass(frozen=True)
class ProvedRun:
    """What one launch took from the machine at its highest: the prompt as long
    as the window, and *sessions* of them at once."""

    context: int
    sessions: int
    peak_bytes: int


@dataclass(frozen=True)
class ProvedModel:
    """One file somebody launched on this engine here, and what it did.

    For an engine that publishes neither what it loads nor what that costs.
    The gate charges these peaks in place of its own arithmetic, so a file with
    no row cannot be served on the engine and a context past the last run cannot
    be approved.
    """

    model_id: str  # `owner/repo/file.gguf`, as `ModelShape.model_id` carries it
    #: The commit of the repository it was launched from, and what a launch
    #: fetches: the same name may hold another file tomorrow.
    revision: str
    file_bytes: int
    gpu_name: str
    runs: tuple[ProvedRun, ...]
    decode_tps: float
    measured_on: str
    #: Bytes of the file the engine reads from disk while it answers. 0 when
    #: the model is wholly in memory.
    disk_bytes: int = 0
    #: What everybody else's answers slow to while one user's long prompt is
    #: read. 0 where nobody measured it with two users.
    others_tps: float = 0
    #: Flags every one of these runs had and a launch repeats: without them the
    #: peaks above are of another launch.
    args: tuple[str, ...] = ()
    #: What each function took and did with this file.
    functions: tuple[ProvedFunction, ...] = ()

    def function(self, name: str) -> ProvedFunction | None:
        return next((f for f in self.functions if f.id == name), None)

    def charge(self, context: int, sessions: int) -> int | None:
        """The peak of the smallest run that covers this one; None when no run does."""
        return min((r.peak_bytes for r in self.runs if r.context >= context and r.sessions >= sessions), default=None)


@dataclass(frozen=True)
class EngineSpec:
    """How one inference engine differs from the others.

    Was ``deploy/flags.py::EngineSpec`` until the launcher's own copy was
    deleted and every caller came here. The wire still says "runtime" --
    ``Deployment.runtime``, the API and the UI are unchanged, because
    ``contracts/`` is frozen and a cosmetic rename would cost a record
    migration for nothing. "Engine" is the word for the thing itself.
    """

    name: str  # our name, from Deployment.runtime
    #: The env var that overrides the container image: a developer's switch,
    #: and it bypasses the release catalog AND the pin (`images.image_source`).
    default_image_env: str
    #: The image the first row of `engines/<name>/releases.json` names; what
    #: a machine whose platform cannot be derived at all is shown. Which
    #: image a LAUNCH runs is the catalog's and the pin's answer, never this.
    default_image: str
    expert_parallel_arg: str | None  # appended when plan.expert_parallel > 1
    health_path: str
    #: How this runtime spells "call yourself this on the wire".
    #:
    #: The renderer appends host, port and the served name to an operator's
    #: own custom command, and an earlier version wrote all three literally
    #: because every runtime took them "under the same three names (verified
    #: against each one's own argparse table)". llama-server is the fourth
    #: and it does not -- it spells this one `--alias`, and it EXITS on an
    #: argument it does not recognise rather than ignoring it, so the generic
    #: spelling would turn every custom command on this runtime into a launch
    #: that dies at argv parsing.
    #:
    #: Defaulted, so the three runtimes the old sentence was true of are
    #: unchanged and the field only has to be set where the claim breaks.
    served_name_arg: str = "--served-model-name"
    #: Environment that points this runtime's persistent state at somewhere
    #: that survives the container. Emitted into the container's env file by
    #: `engines/render.py::base_env`, keyed by engine version and model.
    #:
    #: "Persistent state" rather than "compiled artifacts", which is what this
    #: said when vLLM's compile cache was the only user. The direction does not
    #: matter and the mechanism does: `RUNTIME_CACHE_DIR` is the only writable
    #: path a launched container has, so anything that must outlive one launch
    #: is pointed there whether the runtime writes it (a compile cache) or only
    #: reads it (the tts voice library).
    #:
    #: Empty is still a decision rather than an omission: pointing an unread
    #: variable at a directory would suggest a saving that is not there.
    cache_env: tuple[tuple[str, str], ...] = ()
    #: Whether this runtime can split one model across ranks at all. False is
    #: not "prefers not to": the tts server is a single process holding a
    #: single checkpoint, and a plan with TP=2 against it would commit two
    #: machines to a launch that starts one server and wastes the other. The
    #: refusal is in `sharding_refusal` below so the launch path and the
    #: runtime itself cannot disagree about which degrees are legal.
    shards: bool = True
    #: Appended, with the byte count the fit gate budgeted, when this runtime
    #: can be told the KV cache size outright instead of deriving one.
    #:
    #: vLLM's default sizing is `device total x gpu_memory_utilization` minus
    #: the DEVICE's free-memory drop across its own profiling -- not this
    #: process's allocation. Its own note above that subtraction: "we assume
    #: that the other processes using the same GPU did not change their memory
    #: usage during the profiling." On a box with neighbours that assumption is
    #: false in both directions, and both are fatal: one allocating during the
    #: window is billed to whoever is profiling until the budget goes negative
    #: (`No available memory for the cache blocks`), and one *releasing* trips
    #: an assert outright (`Error in memory profiling ... other processes ...
    #: release GPU memory while vLLM is profiling`).
    #:
    #: Given this flag, `determine_available_memory` returns the figure and
    #: never reaches either -- no derived budget, so nothing a neighbour does
    #: can corrupt it. The number is `fit.breakdown.kv_cache`, which is what
    #: the gate approved the launch against, so this is also the first time the
    #: runtime is asked for the cache the plan actually costed rather than
    #: whatever a fraction of the machine happened to leave over.
    #:
    #: The trade, said out loud: vLLM will now allocate this exactly, and OOM
    #: if the plan was wrong, where before it would quietly settle for less.
    #: The fit gate sizes against live memory precisely so the plan is not
    #: wrong, and a launch that silently gets a smaller KV cache than the plan
    #: promised is a worse failure -- it is the one nobody notices.
    kv_cache_bytes_arg: str | None = None
    #: Appended, with a JSON object this module builds, when the operator asked
    #: for speculative decoding and this runtime can be told about it.
    #:
    #: The value is one argv token of the container's command. That is safe
    #: here and would not be safe for anything a request supplies:
    #: `render_speculative_config` builds the blob from an enum member and an
    #: int, so it cannot contain a quote or a space, and it asserts that
    #: rather than assuming it. The generic `extra_args` channel deliberately
    #: cannot carry this flag at all -- `_EXTRA_ARG_SAFE` in `command.py`
    #: rejects `{`, `"` and spaces, which is exactly right for operator text
    #: and exactly why the control plane has to build this one itself.
    speculative_config_arg: str | None = None
    #: Appended, with no value, when the operator asked to skip CUDA graph
    #: capture and torch.compile entirely. A plain literal token rather than a
    #: format string -- unlike the two flags above, there is no caller value
    #: to substitute, so there is nothing here for a render/validate step to
    #: check.
    enforce_eager_arg: str | None = None
    #: Appended, with a rendered space-separated list of ints the fit gate
    #: never sees, when the operator asked to trim which batch sizes get a
    #: captured graph instead of accepting the runtime's own default list.
    #: The value is built by `render_cudagraph_capture_sizes` below, which
    #: only ever emits digits and single spaces -- every element has already
    #: round-tripped through `int()` by the time it is a string, so unlike
    #: `speculative_config_arg` this carries no quoting and needs no
    #: whole-string grammar to protect the `bash -c` this reaches.
    cudagraph_capture_sizes_arg: str | None = None
    #: Appended, with a value from `render_kv_cache_dtype`, when the operator
    #: asked for a KV cache dtype other than the model's own. Distinct from
    #: `kv_cache_bytes_arg` above: that one says how many BYTES the cache may
    #: use, this one says how WIDE each entry is. The fit gate has always
    #: priced the second and until now could only send the first, so a
    #: request for fp8 bought a halved byte budget filled with fp16 entries.
    kv_cache_dtype_arg: str | None = None
    #: Appended, with a value from `render_quantization`, when the operator
    #: forces a weight quantization scheme rather than letting the runtime
    #: read it off the checkpoint. Same class as `kv_cache_dtype_arg` and the
    #: same danger: this is a FIT-GATE INPUT, not a launch-only choice, so a
    #: runtime with no such flag has to refuse rather than drop.
    quantization_arg: str | None = None
    #: Whether this runtime's context flag sizes a SHARED pool rather than one
    #: sequence.
    #:
    #: Measured, not read: `--ctx-size 2048 --parallel 2` on the pinned image
    #: prints `n_slots = 2, n_ctx_slot = 1024`, and `--ctx-size 8192
    #: --parallel 4` prints `n_ctx_slot = 2048`. llama.cpp divides the number
    #: it is given by the number of server slots.
    #:
    #: vLLM and SGLang do the opposite -- `--max-model-len` is per sequence and
    #: concurrency is its own flag -- and derate's `context_length` means the
    #: per-sequence number, because that is what the fit gate approves and what
    #: the Verdict card puts on screen. So for a runtime with this set, the
    #: renderer (`engines/render.py`) multiplies before it emits the flag.
    #:
    #: Getting this wrong is the quietest failure in the project: nothing
    #: errors, the launch comes up READY, and every request gets
    #: `context / concurrency` of the window the gate approved. Same shape as
    #: the `--kv-cache-dtype` bug this module's header describes, and caught
    #: the same way -- by reading what the server actually printed.
    context_is_shared_pool: bool = False
    #: Which pool of memory a model launched on this runtime is placed in.
    #:
    #: `"gpu"` for the three CUDA runtimes: the budget is
    #: `NodeProfile.addressable_memory`, and a machine reporting none of it
    #: cannot carry a rank. `"host"` for llamacpp, whose budget is what the
    #: node says is free RAM right now.
    #:
    #: It is a claim about what `registry.allocatable_bytes` can ANSWER for,
    #: not about what the runtime prefers. That function branches on device
    #: class -- host memory for `DeviceClass.CPU`, a GPU figure for everything
    #: else -- so a host-pool runtime is placeable exactly where a host answer
    #: exists. Everywhere else the gate would size it against the wrong pool.
    #:
    #: This is the field that used to be implicit in `addressable_memory <= 0`.
    #: While every runtime needed a GPU, "has no GPU memory" and "cannot serve"
    #: were one question asked once; they are two questions now, and the six
    #: places that asked the old one each have to ask the new one. Naming it
    #: here rather than testing device classes at each site is what keeps the
    #: launch path and the node board from drifting apart.
    memory_pool: str = "gpu"
    #: The per-deployment runtime API key (H3): the environment variable the
    #: runtime reads it from, and the flag form for a runtime that also wants
    #: it on the command line.
    api_key_env: str = ""
    api_key_arg: str | None = None
    #: Appended with the resolver's commit sha (M7).
    revision_arg: str | None = None
    #: Appended only when the deployment opted in to the repo's own Python (R2).
    trust_remote_code_arg: str | None = "--trust-remote-code"
    #: Whether ``cache_env`` is a compile cache split per model (M8): a
    #: shared, writable Inductor/Triton tree is a place one model container
    #: can plant `.py`/`.so` the next trusted launch loads.
    cache_per_model: bool = False
    #: Which `EngineOptions` fields this runtime can be told. `env` everywhere
    #: (it rides the NCCL path, which refuses on its own terms); everything
    #: else is a vLLM flag. A non-default field outside this set is refused by
    #: `flags.engine_options_refusal`, never dropped.
    engine_options_supported: frozenset[str] = frozenset({"env"})
    #: The program and its leading tokens: `("vllm", "serve")`,
    #: `("python3", "-m", "sglang.launch_server")`. `argv[0]` becomes the
    #: container's entrypoint, which makes the engine PID 1 of its container.
    binary: tuple[str, ...] = ()
    #: How the model is named on the command line: None for a positional
    #: (vLLM), else the flag (`--model-path`, `-m`, `--model`).
    model_arg: str | None = None
    #: The plan-derived flags, or None where the engine has no such flag. A
    #: None here means `command.argv` emits nothing for that value -- which is
    #: only safe because the refusals in `flags.py` (`sharding_refusal` and
    #: friends) have already refused any value the engine cannot take.
    tp_arg: str | None = None
    pp_arg: str | None = None
    context_arg: str | None = None
    max_seqs_arg: str | None = None
    gpu_util_arg: str | None = None
    #: Appended to every launch after the plan-derived flags.
    fixed_args: tuple[str, ...] = ()
    #: None for an engine that runs one process on one machine.
    multinode: MultiNode | None = None
    container: ContainerDefaults = ContainerDefaults()
    markers: Markers = Markers()
    #: A Python one-liner printing the engine's version, run with the image's
    #: `python3 -c`; None for an engine whose version is read another way
    #: (llama-server `--version`).
    version_probe: str | None = None
    #: Where Prometheus text is served, or None for an engine that has none.
    metrics_path: str | None = None
    #: The files this engine is known to load, where launching them is the only
    #: way to know. None for an engine whose image can be asked.
    proved: tuple[ProvedModel, ...] | None = None
    #: Sessions a launch gets when nobody named a number; None lets
    #: ``fit/sizing.py`` choose from the memory.
    default_max_seqs: int | None = None
    #: It is told how many users only when there is more than one: with the
    #: flag, ds4 serves one user in the mode that never drafts.
    max_seqs_from_two: bool = False
    #: What it can do, every name in `functions.REQUIRED` answered for.
    functions: tuple[EngineFunction, ...] = ()

    def proved_model(self, model_id: str) -> ProvedModel | None:
        return next((m for m in self.proved or () if m.model_id == model_id), None)
