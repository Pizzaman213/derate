"""The one composition every ``engines/<name>/command.py`` builds on.

Written once, here, so the pins, the conditional flags and the engine
options render in one order for every engine; a per-engine module adds only
what is its own -- the model token, the multi-node block -- and passes it in.

The order is the one ``deploy/recipes.py::_serve_command`` produced, as a
list rather than a template: binary, model, served name, host, port, the
plan-derived flags the engine has, its fixed args, expert parallel, the
multi-node block, then the conditional flags in their historical order, the
MTP config, the typed engine options, the operator's ``extra_args`` and,
LAST so they win over any repeat in operator text (argparse keeps the last),
the pins: trust_remote_code, revision, api key.

Values that were single-quoted JSON inside a shell command are plain tokens
now: there is no shell, each token is one argv element to ``docker create``,
and the whole-string grammars in ``flags.py`` still decide what JSON may be.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

from .. import flags
from ..command import IFACE_SENTINEL
from . import functions
from .spec import EngineSpec

if TYPE_CHECKING:
    from ..command import LaunchContext

#: The two flags every engine here spells the same way (verified against
#: each one's own argparse table; llama-server differs only on the served
#: name, which is why that one is a spec field).
HOST_FLAG = "--host"
PORT_FLAG = "--port"
BIND_HOST = "0.0.0.0"

#: Every flag `flags._engine_option_items` can emit, for `RENDERED_FLAGS`.
#: `tests/unit/test_engine_commands.py` holds that function to this list.
ENGINE_OPTION_FLAGS: tuple[str, ...] = (
    "--reasoning-parser", "--enable-auto-tool-choice", "--tool-call-parser",
    "--enable-prefix-caching", "--no-enable-prefix-caching", "--max-num-batched-tokens",
    "--async-scheduling", "--limit-mm-per-prompt", "--mm-processor-cache-gb",
    "--language-model-only", "--hf-overrides", "--override-generation-config",
    "--cpu-offload-gb", "--cpu-offload-params", "--kv-offloading-size",
)


#: An engine that takes only the two parsers (SGLang) renders only these.
PARSER_OPTIONS = frozenset({"reasoning_parser", "tool_call_parser"})
PARSER_OPTION_FLAGS = (("--reasoning-parser", "reasoning_parser"),
                       ("--tool-call-parser", "tool_call_parser"))


def flag_of(template: str | None) -> str | None:
    """The flag token of a spec field that may still carry a ``{placeholder}``
    (``--kv-cache-memory-bytes {kv_cache_memory_bytes}`` -> the first word)."""
    if not template:
        return None
    return template.split()[0]


def model_tokens(spec: EngineSpec, model: str) -> list[str]:
    """``[model]`` for a positional engine, else ``[flag, model]``."""
    return [model] if spec.model_arg is None else [spec.model_arg, model]


def pins(ctx: "LaunchContext") -> list[str]:
    """trust_remote_code, the revision pin and the api-key flag, in that
    order. Last on every command so they win over operator text."""
    spec = ctx.engine
    out: list[str] = []
    if ctx.trust_remote_code and spec.trust_remote_code_arg:
        out.append(spec.trust_remote_code_arg)
    revision = ctx.pinned_revision
    if revision and spec.revision_arg:
        out += [t.format(revision=revision) for t in spec.revision_arg.split()]
    if ctx.runtime_api_key and spec.api_key_arg:
        out += [t.format(api_key=ctx.runtime_api_key) for t in spec.api_key_arg.split()]
    return out


def _plan_flags(ctx: "LaunchContext") -> list[str]:
    spec, plan = ctx.engine, ctx.plan
    out: list[str] = []
    if spec.tp_arg:
        out += [spec.tp_arg, str(plan.tensor_parallel)]
    if spec.pp_arg:
        out += [spec.pp_arg, str(plan.pipeline_parallel)]
    if spec.context_arg:
        # A context flag that sizes a SHARED pool needs the whole pool, not
        # one sequence's share: llama.cpp divides `--ctx-size` by its slot
        # count (`EngineSpec.context_is_shared_pool`, measured on the pinned
        # image), and derate's `context_length` is the per-sequence number the
        # fit gate approved.
        context = ctx.context_length
        if spec.context_is_shared_pool:
            context *= max(1, ctx.max_concurrent_seqs)
        out += [spec.context_arg, str(context)]
    if spec.max_seqs_arg and (ctx.max_concurrent_seqs > 1 or not spec.max_seqs_from_two):
        out += [spec.max_seqs_arg, str(ctx.max_concurrent_seqs)]
    if spec.gpu_util_arg:
        out += [spec.gpu_util_arg, "%.2f" % float(ctx.gpu_memory_utilization)]
    return out


def _conditional_flags(ctx: "LaunchContext") -> list[str]:
    """The flags a request may or may not ask for, each dropped when the
    engine has no such flag -- which is only safe because the matching
    `*_refusal` in flags.py refused the request before it got here."""
    spec = ctx.engine
    out: list[str] = []
    if ctx.kv_cache_memory_bytes and spec.kv_cache_bytes_arg:
        out += [flag_of(spec.kv_cache_bytes_arg), str(int(ctx.kv_cache_memory_bytes))]
    if ctx.speculative is not None and spec.speculative_config_arg:
        out += [
            flag_of(spec.speculative_config_arg),
            flags.render_speculative_config(
                ctx.speculative.method.value,
                ctx.speculative.num_speculative_tokens,
                ctx.speculative.model,
            ),
        ]
    if ctx.enforce_eager and spec.enforce_eager_arg:
        out.append(spec.enforce_eager_arg)
    if ctx.cudagraph_capture_sizes and spec.cudagraph_capture_sizes_arg:
        # `nargs="+"`: one token per size. Under sparkrun's `bash -c` the
        # rendered "1 2 4" was split by the shell; as argv it has to arrive
        # split, or vLLM answers `invalid int value: '1 2 4'` and exits
        # (measured on the pinned image, 2026-12-04).
        out.append(flag_of(spec.cudagraph_capture_sizes_arg))
        out += flags.render_cudagraph_capture_sizes(ctx.cudagraph_capture_sizes).split()
    # `render_kv_cache_dtype` and `render_quantization` RAISE on a value this
    # build cannot request, so the failure lands before a container exists.
    kv_dtype = flags.render_kv_cache_dtype(ctx.kv_dtype)
    if kv_dtype and spec.kv_cache_dtype_arg:
        out += [flag_of(spec.kv_cache_dtype_arg), kv_dtype]
    quantization = flags.render_quantization(ctx.quantization)
    if quantization and spec.quantization_arg:
        out += [flag_of(spec.quantization_arg), quantization]
    # "mtp" is vLLM's generic MTP method; the launch path carries no
    # architecture to pick a per-family one.
    if ctx.speculative_tokens > 0 and spec.speculative_config_arg:
        out += [
            flag_of(spec.speculative_config_arg),
            flags.render_speculative_config("mtp", ctx.speculative_tokens),
        ]
    return out


def _function_flags(ctx: "LaunchContext") -> list[str]:
    """What this file was measured with, then the functions turned on."""
    spec, model_id = ctx.engine, ctx.shape.model_id
    measured = spec.proved_model(model_id)
    return functions.merge(measured.args if measured else (), functions.args(
        spec, model_id, ctx.engine_options.functions, paths=dict(ctx.function_paths),
        folder=flags.saved_dir(spec, model_id, ctx.pinned_revision, ctx.engine_version)))


def serve_argv(ctx: "LaunchContext", *, model: str, multinode: Sequence[str] = ()) -> list[str]:
    """The whole command for one rank, generated or custom.

    *model* is the engine's own spelling of the model (the id, or a GGUF's
    container path); *multinode* is the engine's rendezvous block, empty on
    a single node.
    """
    spec = ctx.engine
    if ctx.custom_command:
        # The operator's own invocation in place of every plan-derived flag.
        # Only the model -- still the fit gate's own resolved id, never
        # operator text -- and the three flags the gateway needs to route to
        # this deployment survive, and those three go LAST so they win
        # however the engine's parser resolves a repeated flag.
        return [
            *spec.binary,
            *model_tokens(spec, model),
            *ctx.custom_command,
            *multinode,
            HOST_FLAG, BIND_HOST,
            PORT_FLAG, str(ctx.port),
            spec.served_name_arg, ctx.served_name,
            *pins(ctx),
        ]
    out = [
        *spec.binary,
        *model_tokens(spec, model),
        spec.served_name_arg, ctx.served_name,
        HOST_FLAG, BIND_HOST,
        PORT_FLAG, str(ctx.port),
        *_plan_flags(ctx),
        *spec.fixed_args,
    ]
    if ctx.plan.expert_parallel > 1 and spec.expert_parallel_arg:
        out.append(spec.expert_parallel_arg)
    out += multinode
    out += _conditional_flags(ctx)
    out += flags.render_engine_options(
        ctx.engine_options, original_window=ctx.original_window, runtime=spec.name)
    out += _function_flags(ctx)
    out += ctx.extra_args
    out += pins(ctx)
    return out


def base_env(ctx: "LaunchContext") -> dict[str, str]:
    """The environment every engine's container gets.

    The compile cache keyed by engine version and model; on a multi-node
    launch the engine's own rendezvous variables and the two socket-interface
    names the node fills in (`IFACE_SENTINEL`); then the operator's measured
    NCCL settings, which come last so a tuned value wins over a default; and
    the per-deployment API key under the engine's own variable.
    """
    spec = ctx.engine
    env: dict[str, str] = dict(flags.cache_env_for(spec, ctx.shape.model_id, ctx.engine_version))
    if len(ctx.hosts) > 1 and spec.multinode is not None:
        env.update(spec.multinode.env)
        env["NCCL_SOCKET_IFNAME"] = IFACE_SENTINEL
        env["GLOO_SOCKET_IFNAME"] = IFACE_SENTINEL
    env.update(sorted(ctx.nccl_env))
    if ctx.runtime_api_key and spec.api_key_env:
        env[spec.api_key_env] = ctx.runtime_api_key
    return env


def rendered_flags(spec: EngineSpec, *extra: str) -> tuple[str, ...]:
    """Every flag `serve_argv` can emit for *spec*, derived from the spec's
    own fields plus the engine module's *extra* (its multi-node block).

    Derived rather than typed: a flag added to the spec is covered the day
    it is added. The engine options' flags come from `flags.ENGINE_OPTION_FLAGS`
    for an engine that takes any of them.
    """
    out: list[str] = [HOST_FLAG, PORT_FLAG, spec.served_name_arg]
    if spec.model_arg:
        out.append(spec.model_arg)
    for template in (
        spec.tp_arg, spec.pp_arg, spec.context_arg, spec.max_seqs_arg, spec.gpu_util_arg,
        spec.expert_parallel_arg, spec.kv_cache_bytes_arg, spec.speculative_config_arg,
        spec.enforce_eager_arg, spec.cudagraph_capture_sizes_arg, spec.kv_cache_dtype_arg,
        spec.quantization_arg, spec.trust_remote_code_arg, spec.revision_arg, spec.api_key_arg,
    ):
        if template:
            out += [t for t in template.split() if t.startswith("-")]
    out += [t for t in spec.fixed_args if t.startswith("-")]
    out += [t for f in spec.functions for c in f.choices for t in c.args if t.startswith("-")]
    out += [t for m in spec.proved or () for args in (m.args, *(a for f in m.functions for _, a in f.args))
            for t in args if t.startswith("-")]
    options = spec.engine_options_supported - {"env"}
    if options and options <= PARSER_OPTIONS:
        out += [flag for flag, name in PARSER_OPTION_FLAGS if name in options]
    elif options:
        out += ENGINE_OPTION_FLAGS
    out += extra
    seen: dict[str, None] = {}
    for token in out:
        seen.setdefault(token, None)
    return tuple(seen)
