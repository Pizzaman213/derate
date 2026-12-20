"""The SGLang recipe for Qwen4 (QSA / DeltaNet / PLE), as one fixed block.

Measured 2026-12-08 on an RTX 5090 (sm120, 32 GB, 30 GB host RAM) against
``lmsysorg/sglang:qwen4`` (SGLang 0.5.24.dev1+gcd1dc28): every flag below
was read off that image's own ``ServerArgs`` argparse table and the command
served ``RadixArk/Qwen4-35B-A3B-NVFP4`` with DFlash2. It is a block rather
than engine options because no other model takes these flags and the image
that owns them is the only one the Qwen4 gate lets SGLang run on
(``fit/qwen4_cache.QWEN4_SGLANG_IMAGES``). None of it is operator text.

Not in ``RENDERED_FLAGS``: pin verification holds EVERY SGLang image to that
list, and the DGX Spark image (0.5.9) has none of these flags.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from backend.contracts import SpeculativeMethod

if TYPE_CHECKING:
    from ...command import LaunchContext

#: SGLang's spelling of the FP8 KV width the Qwen4 gate prices (``fp8``).
KV_CACHE_DTYPE = "fp8_e4m3"

#: Fixed recipe flags, in the order the measured command used them.
BASE: tuple[str, ...] = (
    "--qsa-indexer-dtype", "fp8_e4m3",
    "--linear-attn-prefill-backend", "flashinfer",
    "--linear-attn-decode-backend", "flashinfer",
    "--mamba-ssm-dtype", "bfloat16",
    "--kv-cache-dtype", KV_CACHE_DTYPE,
    "--disable-radix-cache",
    "--chunked-prefill-size", "2048",
    "--cuda-graph-backend-prefill", "disabled",
)

#: Qwen4's own parsers, rendered when the operator named none: thinking in
#: `reasoning_content`, `<tool_call>` blocks as `tool_calls`. A named parser
#: is rendered by the shared engine-options path instead.
DEFAULT_PARSER = "qwen4"

#: On a discrete card the 19 GiB n-gram PLE tables live in pinned host RAM,
#: which is what lets the fit gate leave them off the card
#: (``fit/calculator.device_weight_bytes``). On a unified pool it is the same
#: memory either way, so the flag is not rendered there.
PLE_OFFLOAD = "--ple-offload-embedding"

#: DFlash as SGLang spells it: a block of ``k + 1`` positions (the drafted
#: tokens plus the one verified), the draft's cache at bf16, and block-wise
#: verification -- the measured configuration.
DFLASH_ALGORITHM = "DFLASH"


def dflash_tokens(model: str, num_speculative_tokens: int) -> list[str]:
    """The DFlash block for a draft repo *model* drafting *k* tokens."""
    if type(num_speculative_tokens) is not int or num_speculative_tokens < 1:
        raise ValueError("DFlash needs at least one drafted token")
    return [
        "--speculative-algorithm", DFLASH_ALGORITHM,
        "--speculative-draft-model-path", model,
        "--speculative-dflash-block-size", str(num_speculative_tokens + 1),
        "--speculative-draft-kv-cache-dtype", "bf16",
        "--speculative-use-block-verification",
    ]


def recipe_tokens(ctx: "LaunchContext") -> list[str]:
    """Everything a Qwen4 launch on SGLang adds to the shared command."""
    if ctx.shape.qwen4_cache is None:
        return []
    out = list(BASE)
    options = ctx.engine_options
    if options.reasoning_parser is None:
        out += ["--reasoning-parser", DEFAULT_PARSER]
    if options.tool_call_parser is None:
        out += ["--tool-call-parser", DEFAULT_PARSER]
    out += ["--cuda-graph-max-bs-decode", str(int(ctx.max_concurrent_seqs))]
    if ctx.ple_tables == "host":
        out.append(PLE_OFFLOAD)
    spec = ctx.speculative
    if spec is not None:
        if spec.method is not SpeculativeMethod.DFLASH or not spec.model:
            raise ValueError("Qwen4 on SGLang speculates only with a named DFlash draft")
        from ...command import _check_command_safe

        _check_command_safe(spec.model, "speculative.model")
        out += dflash_tokens(spec.model, spec.num_speculative_tokens)
    return out
