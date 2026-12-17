"""The hermetic matrix of ``tests/Drate_infrince.py``: F1-F31, per engine.

``contexts.json`` names the cases and the keyword arguments of each variant;
this module turns a variant into a ``LaunchContext``, runs the same refusal
ladder ``deploy/manager.py::launch`` runs, renders the rank, and answers one
``Cell`` per (engine, variant). A render case also carries a ``record`` -- argv,
env names, refusal -- which the harness holds against ``EXPECTED.json``; a
check case (``kind`` set) answers PASS/FAIL/SKIP from the engine's own spec
and records nothing.

Nothing here opens a socket or runs docker. Under ten seconds for the whole
table is the budget, and ``tests/unit/test_Drate_infrince.py`` runs it on
every suite run.
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import logging
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from backend.contracts import (
    DeviceClass,
    EngineOptions,
    NodeProfile,
    ParallelismKind,
    ParallelismPlan,
    SpeculativeMethod,
    SpeculativeSpec,
)
from backend.models.Drate_infrince import catalog, container, flags, images
from backend.models.Drate_infrince import platform as platform_mod
from backend.models.Drate_infrince.pins import EnginePinStore, Pin
from backend.models.Drate_infrince.command import (
    LaunchContext,
    Rendezvous,
    WorkloadStart,
    check_context,
    engine_module,
    render,
)
from backend.models.Drate_infrince.engines import SUPPORTED, spec_for
from backend.models.deploy import progress
from backend.models.deploy.relaunch import PAIR_FIELDS
import tests.fixtures as fx
from tests.unit.fakes import GGUF_BY_PATH, GGUF_CONTAINER_PATH, GGUF_HOST_PATH, GGUF_MODEL_ID  # noqa: F401 -- one GGUF fixture, shared with test_launcher

#: ``render`` warns once per unpinned revision, and this table renders dozens
#: of contexts with none on purpose. The warning is for a launch, not a table.
logging.getLogger("backend.models.Drate_infrince.command").setLevel(logging.ERROR)

DATA = Path(__file__).resolve().parent
CONTEXTS = DATA / "contexts.json"
EXPECTED = DATA / "EXPECTED.json"
PLATFORMS = DATA / "platforms.json"
ENGINE_LOGS = DATA / "engine_logs"

#: Row order of every table. A name here that is not in ``engines.SUPPORTED``
#: is a FAIL in its own row rather than a silent omission.
ENGINES: tuple[str, ...] = ("vllm", "sglang", "llamacpp", "tts", "ds4")

HOSTS = ("192.168.11.13", "192.168.11.14", "192.168.11.15", "192.168.11.16")
NODE_IDS = ("spark-01", "spark-02", "spark-03", "spark-04")
RENDEZVOUS = Rendezvous(master_addr=HOSTS[0], master_port=25000, dp_address=HOSTS[0], dp_rpc_port=13345)
#: The GGUF fixture (model id, host path, container path) is ``tests/unit/
#: fakes.py``'s, imported above: one spelling for the harness and the unit tests.
HF_CACHE_ROOT = Path("/home/op/.cache/huggingface")
IMAGE_PROBE_MARKER = "derate-imageprobe:"

PASS, FAIL, REFUSED, SKIP = "PASS", "FAIL", "REFUSED", "SKIP"


@dataclass(frozen=True)
class Outcome:
    """What one render produced: the argv, the env NAMES (never values -- the
    runtime key is one of them) and the refusal sentence if it was refused."""

    argv: list[str] = field(default_factory=list)
    env_names: list[str] = field(default_factory=list)
    refusal: str | None = None

    def as_dict(self) -> dict:
        return {"argv": list(self.argv), "env_names": list(self.env_names), "refusal": self.refusal}


@dataclass
class Cell:
    status: str
    detail: str = ""
    record: dict | None = None

    def label(self) -> str:
        return self.status if not self.detail else f"{self.status}({self.detail})"


@dataclass(frozen=True)
class Case:
    id: str
    title: str
    kind: str  # "render" or a check kind
    variants: dict[str, dict]

    def sub_id(self, variant: str) -> str:
        return self.id if not variant else f"{self.id}/{variant}"


def load_cases() -> tuple[dict, list[Case]]:
    """``(defaults, cases)`` off ``contexts.json``."""
    data = json.loads(CONTEXTS.read_text())
    cases = []
    for row in data["cases"]:
        variants = row.get("variants") or {"": row.get("kwargs") or {}}
        cases.append(Case(row["id"], row.get("title", ""), row.get("kind", "render"), variants))
    return data["defaults"], cases


# --------------------------------------------------------------------------
# Context construction
# --------------------------------------------------------------------------


def _plan(over: dict, nodes: int) -> ParallelismPlan:
    tp = int(over.get("tensor_parallel", 1))
    pp = int(over.get("pipeline_parallel", 1))
    ep = int(over.get("expert_parallel", 1))
    dp = int(over.get("data_parallel", 1))
    if nodes == 1 and tp * pp * dp == 1:
        kind = ParallelismKind.EXPERT if ep > 1 else ParallelismKind.SINGLE_NODE
    elif dp > 1:
        kind = ParallelismKind.HYBRID
    elif pp > 1:
        kind = ParallelismKind.PIPELINE
    else:
        kind = ParallelismKind.TENSOR
    return ParallelismPlan(
        kind=kind, tensor_parallel=tp, pipeline_parallel=pp, expert_parallel=ep,
        data_parallel=dp, node_ids=list(NODE_IDS[:nodes]), reason="harness",
        measured_link_gbps=19.2 if nodes > 1 else 0.0, rejected=[],
    )


def _speculative(raw: dict | None) -> SpeculativeSpec | None:
    if not raw:
        return None
    return SpeculativeSpec(
        method=SpeculativeMethod(raw["method"]),
        num_speculative_tokens=int(raw["num_speculative_tokens"]),
        draft_bytes=int(raw.get("draft_bytes", 0)),
        draft_params=int(raw.get("draft_params", 0)),
        model=raw.get("model"),
        draft_kv_ratio=float(raw.get("draft_kv_ratio", 0.0)),
    )


def _engine_options(raw: dict | None) -> EngineOptions:
    if not raw:
        return EngineOptions()
    kw = dict(raw)
    for key in PAIR_FIELDS:
        if key in kw:
            kw[key] = tuple((str(k), v) for k, v in kw[key])
    return EngineOptions(**kw)


def build_context(engine: str, variant: dict, defaults: dict) -> LaunchContext:
    """A ``LaunchContext`` for *engine* from one variant over the defaults.

    A `GGUF_BY_PATH` row reads a GGUF (``model_path_in_container`` set, the
    resolved scheme-less id as ``model_id``); every other row serves the
    70B dense fixture, which is what ``tests/unit/test_engine_commands.py``
    renders too, so the two cannot disagree about a baseline.
    """
    kw = {**defaults, **variant}
    nodes = int(kw.pop("nodes"))
    kw.pop("rank", None)
    shape = fx.LLAMA_3_3_70B
    model_path = None
    if engine in GGUF_BY_PATH:
        shape = dataclasses.replace(shape, model_id=GGUF_MODEL_ID)
        model_path = GGUF_CONTAINER_PATH
    plan = _plan(kw.pop("plan", {}) or {}, nodes)
    return LaunchContext(
        shape=shape,
        plan=plan,
        engine=spec_for(engine),
        context_length=int(kw["context_length"]),
        max_concurrent_seqs=int(kw["max_concurrent_seqs"]),
        served_name=kw["served_name"],
        port=int(kw["port"]),
        gpu_memory_utilization=float(kw["gpu_memory_utilization"]),
        kv_cache_memory_bytes=kw.get("kv_cache_memory_bytes"),
        speculative=_speculative(kw.get("speculative")),
        extra_args=tuple(kw.get("extra_args") or ()),
        custom_command=tuple(kw.get("custom_command") or ()),
        enforce_eager=bool(kw.get("enforce_eager", False)),
        cudagraph_capture_sizes=tuple(kw["cudagraph_capture_sizes"]) if kw.get("cudagraph_capture_sizes") else None,
        kv_dtype=kw.get("kv_dtype"),
        quantization=kw.get("quantization"),
        nccl_env=tuple(sorted((kw.get("nccl_env") or {}).items())),
        runtime_api_key=kw.get("runtime_api_key"),
        revision=kw.get("revision"),
        speculative_tokens=int(kw.get("speculative_tokens", 0)),
        trust_remote_code=bool(kw.get("trust_remote_code", False)),
        engine_options=_engine_options(kw.get("engine_options")),
        original_window=kw.get("original_window"),
        image=kw["image"],
        engine_version=kw["engine_version"],
        hosts=HOSTS[:nodes],
        rendezvous=RENDEZVOUS if nodes > 1 else None,
        model_path_in_container=model_path,
        deployment_id="dep-harness",
        workload_id="dw-0123456789ab",
    )


# --------------------------------------------------------------------------
# The refusal ladder, in the manager's order, then the render
# --------------------------------------------------------------------------


def gate(ctx: LaunchContext) -> str | None:
    """Every pre-launch refusal the coordinator asks before a container
    exists, in ``deploy/manager.py::launch``'s order, or None."""
    name, plan = ctx.engine.name, ctx.plan
    world = max(1, plan.tensor_parallel * plan.pipeline_parallel * plan.data_parallel)
    refusal = flags.sharding_refusal(
        name, plan.tensor_parallel, plan.pipeline_parallel, plan.expert_parallel, plan.data_parallel
    )
    if refusal:
        return refusal
    try:
        check_context(ctx)
    except ValueError as exc:
        return str(exc)
    if ctx.speculative is not None:
        refusal = flags.speculative_refusal(name, ctx.speculative.method.value)
        if refusal:
            return refusal
    for refusal in (
        flags.graph_capture_refusal(name, ctx.enforce_eager, ctx.cudagraph_capture_sizes),
        flags.kv_cache_dtype_refusal(name, ctx.kv_dtype),
        flags.quantization_refusal(name, ctx.quantization),
        flags.llamacpp_model_refusal(name, ctx.shape.model_id),
    ):
        if refusal:
            return refusal
    nccl = {**dict(ctx.nccl_env), **dict(ctx.engine_options.env)}
    refusal = flags.nccl_env_refusal(name, nccl, world_size=world)
    if refusal:
        return refusal
    return flags.engine_options_refusal(ctx.engine_options, name, world_size=world)


def outcome_for(ctx: LaunchContext, rank: int) -> tuple[Outcome, WorkloadStart | None]:
    refusal = gate(ctx)
    if refusal:
        return Outcome(refusal=refusal), None
    try:
        start = render(ctx, rank)
    except ValueError as exc:
        return Outcome(refusal=str(exc)), None
    return Outcome(argv=list(start.argv), env_names=[k for k, _ in start.env]), start


# --------------------------------------------------------------------------
# Assertions on top of the record, where a case's title claims one
# --------------------------------------------------------------------------


def _check_f5(engine: str, ctx: LaunchContext, out: Outcome) -> str | None:
    want = "8192" if engine == "llamacpp" else "4096"
    flag = ctx.engine.context_arg
    if flag not in out.argv or out.argv[out.argv.index(flag) + 1] != want:
        return f"{flag} should carry {want}"
    return None


def _check_f9(engine: str, ctx: LaunchContext, out: Outcome) -> str | None:
    if "--speculative-config" not in out.argv:
        return "--speculative-config missing"
    blob = out.argv[out.argv.index("--speculative-config") + 1]
    if not flags._SPECULATIVE_CONFIG_SAFE.match(blob):
        return f"{blob!r} fails the whole-string grammar"
    parsed = json.loads(blob)
    if parsed.get("method") != "eagle3" or parsed.get("num_speculative_tokens") != 3:
        return f"rendered {blob}"
    return None


def _check_f15(engine: str, ctx: LaunchContext, out: Outcome) -> str | None:
    i = out.argv.index("--foo")
    # The pins that follow extra_args are the engine's own: llama-server has no
    # trust-remote-code flag at all, so nothing follows there.
    pins = [ctx.engine.trust_remote_code_arg] if ctx.engine.trust_remote_code_arg else []
    if out.argv[i + 1] != "1" or out.argv[i + 2:] != pins:
        return f"extra_args not immediately before the pins: {out.argv[i:]}"
    return None


def _check_f17(engine: str, ctx: LaunchContext, out: Outcome) -> str | None:
    spec = ctx.engine
    if spec.context_arg in out.argv and out.argv.count(spec.context_arg) > 1:
        return "the generated context flag survived the custom command"
    tail = ["--host", "0.0.0.0", "--port", "8100", spec.served_name_arg, "llama"]
    if out.argv[-6:] != tail:
        return f"routing is not last: {out.argv[-6:]}"
    return None


def _check_f20(engine: str, ctx: LaunchContext, out: Outcome) -> str | None:
    pinned = ctx.pinned_revision is not None and ctx.engine.revision_arg is not None
    has = ctx.revision in out.argv
    if pinned != has:
        return f"revision {ctx.revision!r} {'absent' if pinned else 'present'} in argv"
    return None


def _check_f21(engine: str, ctx: LaunchContext, out: Outcome) -> str | None:
    key, spec = ctx.runtime_api_key, ctx.engine
    if spec.api_key_env and spec.api_key_env not in out.env_names:
        return f"{spec.api_key_env} not in the env"
    if spec.api_key_arg:
        if key not in out.argv:
            return "sglang takes the key on its command line and it is not there"
        return None
    if key in out.argv:
        return "the key is on the command line"
    return None


CHECKS: dict[str, Callable[[str, LaunchContext, Outcome], str | None]] = {
    "F5": _check_f5, "F9": _check_f9, "F15": _check_f15, "F17": _check_f17,
    "F20": _check_f20, "F21": _check_f21,
}


def render_cell(engine: str, case: Case, variant: str, defaults: dict) -> tuple[Cell, Outcome]:
    kw = case.variants[variant]
    ctx = build_context(engine, kw, defaults)
    out, _ = outcome_for(ctx, int(kw.get("rank", defaults.get("rank", 0))))
    if out.refusal:
        return Cell(REFUSED, out.refusal, out.as_dict()), out
    check = CHECKS.get(case.id)
    reason = check(engine, ctx, out) if check else None
    return Cell(FAIL if reason else PASS, reason or "", out.as_dict()), out


# --------------------------------------------------------------------------
# The checks (F22-F31)
# --------------------------------------------------------------------------


def _markers(engine: str, rendered: list[Outcome]) -> Cell:
    log_path = ENGINE_LOGS / f"{engine}.log"
    if not log_path.is_file():
        return Cell(SKIP, f"no captured log: run --live --engine {engine}")
    spec = spec_for(engine)
    seen: list[str] = []
    fraction = False
    for line in log_path.read_text(errors="replace").splitlines():
        reading = progress.from_runtime_log(line, spec.markers)
        if reading is None:
            continue
        if reading.fatal:
            return Cell(FAIL, f"a fatal marker fired inside the healthy log: {line.strip()[:80]}")
        if not seen or seen[-1] != reading.phase:
            seen.append(reading.phase)
        fraction = fraction or reading.fraction is not None
    if "loading" not in seen or "starting" not in seen:
        return Cell(FAIL, f"phases read off the log: {seen or 'none'}; need loading then starting")
    if seen.index("loading") > seen.index("starting"):
        return Cell(FAIL, f"starting was read before loading: {seen}")
    if spec.markers.shards_re and not fraction:
        return Cell(FAIL, "shards_re never yielded a fraction")
    fatal_path = ENGINE_LOGS / f"{engine}.fatal.log"
    if not fatal_path.is_file():
        return Cell(FAIL, f"{fatal_path.name} missing beside {log_path.name}")
    reading = progress.from_runtime_log(fatal_path.read_text(errors="replace"), spec.markers)
    if reading is None or not reading.fatal:
        return Cell(FAIL, f"{fatal_path.name} did not set fatal")
    return Cell(PASS)


def _paths(engine: str, rendered: list[Outcome]) -> Cell:
    spec = spec_for(engine)
    for name, value in (("health_path", spec.health_path), ("metrics_path", spec.metrics_path)):
        if value is None and name == "metrics_path":
            continue
        if not value or not value.startswith("/"):
            return Cell(FAIL, f"{name}={value!r}")
    return Cell(PASS, record={"argv": [spec.health_path, spec.metrics_path or ""], "env_names": [], "refusal": None})


def _compiles(source: str, label: str) -> str | None:
    try:
        compile(source, f"<{label}>", "exec")
    except SyntaxError as exc:
        return f"{label} does not compile: {exc.msg} (line {exc.lineno})"
    return None


def _version_probe(engine: str, rendered: list[Outcome]) -> Cell:
    probe = spec_for(engine).version_probe
    if probe is None:
        if len(spec_for(engine).binary) == 1:  # `<binary> --version`
            return Cell(PASS)
        return Cell(FAIL, "no version_probe and the version is not read another way")
    reason = _compiles(probe, "version_probe")
    return Cell(FAIL, reason) if reason else Cell(PASS)


def _probe_sources(engine: str) -> dict[str, str]:
    """``{name: source}`` of the probe scripts an engine has: its own
    ``probe.py`` once Step 6 ships one, else what exists today (``FLAG_PROBE``
    in the engine package, the image probe in ``resolver/imageprobe.py``)."""
    found: dict[str, str] = {}
    for module_name in (f"backend.models.Drate_infrince.engines.{engine}.probe",
                        f"backend.models.Drate_infrince.engines.{engine}"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        for name in ("IMAGE_PROBE", "FLAG_PROBE"):
            source = getattr(module, name, None)
            if isinstance(source, str) and name not in found:
                found[name] = source
    if "IMAGE_PROBE" not in found:
        from backend.models.resolver import imageprobe

        source = getattr(imageprobe, "SCRIPTS", {}).get(engine)
        if isinstance(source, str):
            found["IMAGE_PROBE"] = source
    return found


def _probe_scripts(engine: str, rendered: list[Outcome]) -> Cell:
    sources = _probe_sources(engine)
    if not sources:
        return Cell(SKIP, f"{engine} has no IMAGE_PROBE or FLAG_PROBE")
    for name, source in sources.items():
        reason = _compiles(source, name)
        if reason:
            return Cell(FAIL, reason)
        if name == "IMAGE_PROBE" and IMAGE_PROBE_MARKER not in source:
            return Cell(FAIL, f"IMAGE_PROBE prints no {IMAGE_PROBE_MARKER!r} line")
    return Cell(PASS, record={"argv": sorted(sources), "env_names": [], "refusal": None})


def _rendered_flags(engine: str, rendered: list[Outcome]) -> Cell:
    declared = set(engine_module(engine).RENDERED_FLAGS)
    skip = len(spec_for(engine).binary)  # `python3 -m pkg` is the program, not a flag
    seen = {t for out in rendered for t in out.argv[skip:] if t.startswith("-") and not _OPERATOR_TOKEN.match(t)}
    missing = sorted(seen - declared - OPERATOR_FLAGS)
    if missing:
        return Cell(FAIL, f"rendered but not in RENDERED_FLAGS: {', '.join(missing)}")
    return Cell(PASS, f"{len(seen)} flags")


#: Flags that are the operator's own (extra_args / custom_command in
#: contexts.json) and deliberately absent from an engine's RENDERED_FLAGS.
OPERATOR_FLAGS = frozenset({"--foo", "--seed", "--max-model-len"})
_OPERATOR_TOKEN = re.compile(r"^-\d")  # a negative number is a value, not a flag


def platform_profile(key: str) -> tuple[NodeProfile, int | None]:
    """``(profile, live_budget)`` for one row of ``platforms.json``."""
    row = json.loads(PLATFORMS.read_text())["platforms"][key]
    profile = NodeProfile(
        node_id=row["node_id"], hostname=row["node_id"], address="10.0.0.9",
        device_class=DeviceClass(row["device_class"]), gpu_name=row["gpu_name"],
        gpu_count=int(row["gpu_count"]), total_memory=int(row["total_memory"]),
        addressable_memory=int(row["addressable_memory"]),
        memory_bandwidth_gbps=float(row["memory_bandwidth_gbps"]),
        compute_capability=row["compute_capability"], driver_version="580.95.05",
        arch=row["arch"],
    )
    return profile, row["live_budget"]


def platform_refusal(engine: str, profile: NodeProfile, live_budget: int | None) -> str | None:
    """Why *engine* cannot be placed on this machine, or None: the two
    predicates in the order the launch path asks them -- memory first
    (`flags.placement_refusal`), then the image (`platform.platform_refusal`,
    catalog only: the harness has no pin store)."""
    refusal = flags.placement_refusal(engine, profile.node_id, profile.addressable_memory, live_budget)
    if refusal:
        return refusal
    return platform_mod.platform_refusal(engine, profile, env={})


def _placement(engine: str, variant: dict) -> Cell:
    profile, live_budget = platform_profile(variant["platform"])
    refusal = platform_refusal(engine, profile, live_budget)
    record = {"argv": [], "env_names": [], "refusal": refusal}
    return Cell(REFUSED if refusal else PASS, refusal or "", record)


def _sharding(engine: str, rendered: list[Outcome]) -> Cell:
    spec = spec_for(engine)
    refusal = flags.sharding_refusal(engine, 2, 1)
    record = {"argv": [], "env_names": [], "refusal": refusal}
    if spec.shards and refusal:
        return Cell(FAIL, f"a sharding engine refused tp=2: {refusal}", record)
    if not spec.shards and not refusal:
        return Cell(FAIL, "a single-process engine accepted tp=2", record)
    return Cell(REFUSED if refusal else PASS, refusal or "", record)


def _model_arg(engine: str, defaults: dict) -> Cell:
    ctx = build_context(engine, {}, defaults)
    out, _ = outcome_for(ctx, 0)
    if out.refusal:
        return Cell(FAIL, f"the baseline was refused: {out.refusal}", out.as_dict())
    spec = ctx.engine
    head = out.argv[len(spec.binary):]
    model = GGUF_CONTAINER_PATH if engine in GGUF_BY_PATH else ctx.shape.model_id
    want = [model] if spec.model_arg is None else [spec.model_arg, model]
    if head[: len(want)] != want:
        return Cell(FAIL, f"model tokens {head[:2]} != {want}", out.as_dict())
    if engine in GGUF_BY_PATH and not model.startswith(container.HF_CACHE_MOUNT + "/"):
        return Cell(FAIL, f"GGUF path {model} is outside the cache mount", out.as_dict())
    return Cell(PASS, record={"argv": want, "env_names": [], "refusal": None})


def _container(engine: str, defaults: dict) -> Cell:
    ctx = build_context(engine, {}, defaults)
    out, start = outcome_for(ctx, 0)
    if start is None:
        return Cell(FAIL, f"the baseline was refused: {out.refusal}")
    spec = ctx.engine
    args = container.create_args(start, hf_cache_root=HF_CACHE_ROOT, uid_gid=(1000, 1000), infiniband=True)
    env_names = [line.split("=", 1)[0] for line in container.env_file(start).decode().splitlines()]
    record = {"argv": args, "env_names": env_names, "refusal": None}
    if args[args.index("--shm-size") + 1] != spec.container.shm_size:
        return Cell(FAIL, f"--shm-size is not {spec.container.shm_size}", record)
    if ("--gpus" in args) != spec.container.needs_gpu:
        return Cell(FAIL, f"--gpus present={'--gpus' in args}, needs_gpu={spec.container.needs_gpu}", record)
    if (spec.container.path_env is not None) != ("PATH" in env_names):
        return Cell(FAIL, f"PATH in env={'PATH' in env_names}, path_env={spec.container.path_env!r}", record)
    if args[args.index("--entrypoint") + 1] != spec.binary[0]:
        return Cell(FAIL, f"entrypoint is not {spec.binary[0]}", record)
    if "HF_HUB_OFFLINE" not in env_names:
        return Cell(FAIL, "HF_HUB_OFFLINE missing with the cache mounted", record)
    return Cell(PASS, record=record)


def _catalog(engine: str, variant: dict) -> Cell:
    """F31: which release row each of the eight platforms gets (recorded, so
    a row that stops or starts matching is a reviewed drift), and that
    `images.image_source` ranks env over pin over catalog over default."""
    spec = spec_for(engine)
    rows, problems = catalog.load(engine)
    if problems:
        return Cell(FAIL, "; ".join(problems))
    table: list[str] = []
    first: platform_mod.Platform | None = None
    for key in json.loads(PLATFORMS.read_text())["platforms"]:
        profile, _ = platform_profile(key)
        platform = platform_mod.derive(profile)
        if isinstance(platform, str):
            table.append(f"{key}=refused")
            continue
        row = catalog.select(engine, platform, rows=rows)
        table.append(f"{key}={row.id if row else '-'}")
        if row is not None and first is None:
            first = platform
    record = {"argv": table, "env_names": [], "refusal": None}
    if first is None:
        return Cell(FAIL, "no platform in platforms.json gets a row", record)
    with tempfile.TemporaryDirectory() as tmp:
        pins = EnginePinStore(Path(tmp) / "engines.json")
        pinned = Pin(id="pinned-row", image="example/pinned:1", digest=None, engine_version="9.9",
                     platforms=(first.key,), verified_at="2026-01-01T00:00:00+00:00")
        pins.set_current(engine, pinned)
        env_choice = images.image_source(spec, first, pins=pins, env={spec.default_image_env: "example/env:1"})
        pin_choice = images.image_source(spec, first, pins=pins, env={})
        # A platform the pin was NOT verified on: the pin must not be served
        # there, whatever the catalog says for it.
        other = dataclasses.replace(first, cc=0.1) if first.cc is not None else dataclasses.replace(first, accel="cuda", cc=0.1)
        other_choice = images.image_source(spec, other, pins=pins, env={})
        default_choice = images.image_source(spec, None, pins=pins, env={})
    got = [c.source if c else None for c in (env_choice, pin_choice, other_choice, default_choice)]
    if got[0] != "env" or got[1] != "pin" or got[3] != "default":
        return Cell(FAIL, f"image_source precedence env>pin>catalog>default broke: {got}", record)
    if other_choice is not None and other_choice.source != "catalog":
        return Cell(FAIL, f"a pin verified on {first.key} was served to {other.key}", record)
    return Cell(PASS, " ".join(table), record)


def check_cell(engine: str, case: Case, variant: str, defaults: dict, rendered: list[Outcome]) -> Cell:
    kw = case.variants[variant]
    if case.kind == "placement":
        return _placement(engine, kw)
    if case.kind == "catalog":
        return _catalog(engine, kw)
    if case.kind == "model_arg":
        return _model_arg(engine, defaults)
    if case.kind == "container":
        return _container(engine, defaults)
    handler = _CHECKS_BY_KIND.get(case.kind)
    if handler is None:
        return Cell(FAIL, f"unknown case kind {case.kind!r} in contexts.json")
    return handler(engine, rendered)


_CHECKS_BY_KIND: dict[str, Callable[[str, list[Outcome]], Cell]] = {
    "markers": _markers, "paths": _paths, "version_probe": _version_probe,
    "probe_scripts": _probe_scripts, "rendered_flags": _rendered_flags, "sharding": _sharding,
}


# --------------------------------------------------------------------------
# One engine, whole; and the drift against EXPECTED.json
# --------------------------------------------------------------------------


def run_engine(engine: str, defaults: dict, cases: list[Case]) -> dict[str, Cell]:
    """Every variant of every case for one engine, keyed by sub id."""
    cells: dict[str, Cell] = {}
    if engine not in SUPPORTED:
        for case in cases:
            for variant in case.variants:
                cells[case.sub_id(variant)] = Cell(FAIL, f"{engine} is not in engines.SUPPORTED")
        return cells
    rendered: list[Outcome] = []
    for case in cases:
        for variant in case.variants:
            if case.kind != "render":
                continue
            try:
                cell, out = render_cell(engine, case, variant, defaults)
            except Exception as exc:  # noqa: BLE001 -- a crash is a FAIL cell, named
                cell, out = Cell(FAIL, f"{type(exc).__name__}: {exc}"), Outcome()
            cells[case.sub_id(variant)] = cell
            if not out.refusal:
                rendered.append(out)
    for case in cases:
        for variant in case.variants:
            if case.kind == "render":
                continue
            try:
                cells[case.sub_id(variant)] = check_cell(engine, case, variant, defaults, rendered)
            except Exception as exc:  # noqa: BLE001
                cells[case.sub_id(variant)] = Cell(FAIL, f"{type(exc).__name__}: {exc}")
    return cells


def drift(engine: str, sub_id: str, got: dict | None, want: dict | None) -> tuple[str, str] | None:
    """``("regression" | "improvement", sentence)`` when the record disagrees
    with EXPECTED.json, else None.

    A refusal that became a render is the one improvement; everything else
    that moved is a regression, because an argv or a sentence that changed
    needs a person whichever way it changed -- the same rule
    ``tests/model_sweep.py`` applies to a shape that moved.
    """
    if got is None:
        return None
    if want is None:
        return ("regression", f"{engine} {sub_id}: no entry in {EXPECTED.name}; regenerate and review the diff")
    if want.get("refusal") and not got.get("refusal"):
        return ("improvement", f"{engine} {sub_id}: was refused ({want['refusal'][:90]}...), now renders")
    if got.get("refusal") and not want.get("refusal"):
        return ("regression", f"{engine} {sub_id}: rendered before, now refused: {got['refusal']}")
    if got.get("refusal") != want.get("refusal"):
        return ("regression", f"{engine} {sub_id}: refused for a different reason.\n"
                              f"      expected: {want.get('refusal')}\n      got:      {got.get('refusal')}")
    for key in ("argv", "env_names"):
        if list(got.get(key) or []) != list(want.get(key) or []):
            return ("regression", f"{engine} {sub_id}: {key} changed.\n"
                                  f"      expected: {want.get(key)}\n      got:      {got.get(key)}")
    return None
