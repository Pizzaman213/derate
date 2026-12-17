"""The render and refusal functions over the engine table.

Every function here reads `EngineSpec` (``engines/``) and either renders one
flag value for an engine's command line (`render_kv_cache_dtype`,
`render_quantization`, `render_speculative_config`,
`render_cudagraph_capture_sizes`, `render_engine_options`) or says, as a
sentence, why an engine cannot be told something (`*_refusal`). The
composition of a whole command line is `engines/render.py`; the per-engine
modules under `engines/<name>/command.py` build on it.

Two rules hold throughout:

1. A request the engine's table has no flag for is REFUSED, never dropped.
   The fit gate has already approved a plan on the strength of that request
   (a KV width, a quantization, a draft head's memory), so dropping it means
   a launch that honours the budget and serves something other than what
   was approved, with nothing on screen to say so.
2. Every value that reaches a command line or an env file is validated as the
   rendered string, against a whole-string grammar, not as its inputs. The
   allowlists (`VLLM_KV_CACHE_DTYPES`, `VLLM_QUANTIZATION_METHODS`, the
   parser names, `NCCL_TUNABLES`) were read off the pinned image's own
   tables, and the commands that read them are cited beside each one.
"""

from __future__ import annotations

import json
import re
import dataclasses
from typing import Any, Mapping, Sequence

from backend.contracts.deployment import EngineOptions
from backend.models.resolver.gguf_names import is_hub_gguf_blob as _is_hub_gguf_blob
from backend.contracts.quant import BYTES_PER_PARAM
from .engines import ENGINES, RUNTIME_CACHE_DIR, EngineSpec, functions, spec_for


#: What `--kv-cache-dtype` accepts, read off the pinned image's own
#: `CacheConfig.cache_dtype` rather than copied from a changelog -- the same
#: stance `imageprobe.py` takes for the architecture table, and for the same
#: reason: a table that claims a value the image cannot load is a launch that
#: clears every gate and dies, and one that refuses a value the image accepts
#: is a 400 on a servable configuration.
#:
#: Re-read it with:
#:   docker run --rm --entrypoint python3 <image> -c \
#:     "from vllm.config import CacheConfig; import typing; \
#:      print(typing.get_args(CacheConfig.__annotations__['cache_dtype']))"
VLLM_KV_CACHE_DTYPES: frozenset[str] = frozenset({
    "auto", "float16", "bfloat16", "fp8", "fp8_e4m3", "fp8_e5m2", "fp8_inc",
    "fp8_ds_mla", "nvfp4_ds_mla", "nvfp4", "nvfp4_4over6",
    "turboquant_k8v4", "turboquant_4bit_nc", "turboquant_k3v4_nc",
    "turboquant_3bit_nc",
    "int4_per_token_head", "int8_per_token_head", "fp8_per_token_head",
})

#: derate's KV vocabulary (`fit/kv.py::KV_ELEM_BYTES`) is not vLLM's, because
#: one names a WIDTH the gate prices and the other names a KERNEL the engine
#: runs. These are the only ones where the two mean the same thing.
#:
#: Everything mapping to None is "the model's own dtype" -- the gate's default,
#: and the case where passing no flag is exactly right. `int8`/`fp32` are
#: deliberately ABSENT rather than mapped: the gate can price them and this
#: image cannot serve them, and that gap is a refusal, not a silent
#: substitution.
_KV_DTYPE_TO_VLLM: dict[str, str | None] = {
    "": None, "auto": None, "model": None, "none": None,
    "fp16": None, "float16": None, "half": None,
    "bf16": None, "bfloat16": None,
    "fp8": "fp8", "float8": "fp8",
    "fp8_e4m3": "fp8_e4m3",
    "fp8_e5m2": "fp8_e5m2",
}


#: Every environment variable the pinned image's NCCL honours, read off
#: `libnccl.so.2`'s own string table rather than off a changelog -- the same
#: evidence rule `VLLM_KV_CACHE_DTYPES` follows, and for the same reason: a
#: name this build accepts and the runtime ignores is a setting that vanishes
#: in silence, which is the one failure this module exists to prevent.
#:
#: NCCL **2.31.2**, as shipped in ghcr.io/pizzaman213/derate/vllm-audio --
#: which is the loaded `libnccl.so.2`, not what torch reports.
#: `torch.cuda.nccl.version()` says 2.29.7 there: that is the version torch
#: was COMPILED against, and the runtime error text names 2.31.2. Read the
#: library, not the binding. A different image is a different table.
#:
#: The ones that matter for derate's regime are the small-message knobs --
#: NCCL_PROTO, NCCL_ALGO, NCCL_MIN_NCHANNELS/NCCL_MAX_NCHANNELS, NCCL_NTHREADS,
#: NCCL_BUFFSIZE, NCCL_IB_QPS_PER_CONNECTION. A tensor-parallel decode step
#: moves ~5.6 KB per exchange and pays ~86 exchanges, so essentially all of the
#: wire cost is per-collective overhead rather than bytes. WHICH VALUES ARE
#: RIGHT IS NOT KNOWN: nothing has measured a collective on this fabric, and
#: `tests/nccl_sweep.py` is what would. Do not guess one in here.
#: A bare token: no quotes, no spaces, nothing a shell would reinterpret.
#: Same rule as `_EXTRA_ARG_SAFE` in `command.py`: an env value that reaches
#: a container's environment file.
_NCCL_VALUE_SAFE = re.compile(r"^[A-Za-z0-9,._:+/-]+$")

NCCL_TUNABLES: frozenset[str] = frozenset({
    "NCCL_ALGO", "NCCL_ALLGATHERV_ENABLE", "NCCL_ALLOC_P2P_NET_LL_BUFFERS",
    "NCCL_BUFFSIZE", "NCCL_CE_COLL_AG_MULTICAST_THRESHOLD",
    "NCCL_CFT_ENABLE", "NCCL_CGA_CLUSTER_SIZE", "NCCL_CHECK_MODE",
    "NCCL_CHECK_POINTERS", "NCCL_CHUNK_SIZE", "NCCL_COLLNET_ENABLE",
    "NCCL_COLLNET_NODE_THRESHOLD", "NCCL_COMM_BLOCKING", "NCCL_COMM_ID",
    "NCCL_COMM_SHRINK_SHARE_RESOURCES", "NCCL_COMM_SPLIT_SHARE_RESOURCES",
    "NCCL_CONF_FILE", "NCCL_CONNECT_ROUND_MAX_PEERS", "NCCL_CROSS_NIC",
    "NCCL_CTA_POLICY", "NCCL_CUMEM_ENABLE", "NCCL_CUMEM_HOST_ENABLE",
    "NCCL_DEBUG", "NCCL_DEBUG_FILE", "NCCL_DEBUG_SUBSYS",
    "NCCL_DEBUG_TIMESTAMP_FORMAT", "NCCL_DEBUG_TIMESTAMP_LEVELS",
    "NCCL_DEV_API_JIT", "NCCL_DIAGNOSTICS_ECC_THRESHOLD",
    "NCCL_DISABLE_MEM_MANAGER", "NCCL_DMABUF_ENABLE",
    "NCCL_ELASTIC_BUFFER_REGISTER", "NCCL_ENABLE_VERSION_CHECK",
    "NCCL_ENQUEUE_REARCH_ENABLE", "NCCL_ENV_PLUGIN",
    "NCCL_GDAKI_USE_RELIABLE_DB", "NCCL_GDRCOPY_ENABLE",
    "NCCL_GDRCOPY_FIFO_ENABLE", "NCCL_GDRCOPY_FLUSH_ENABLE",
    "NCCL_GDRCOPY_SYNC_ENABLE", "NCCL_GDRCOPY_USE_INTERNAL_DMABUF",
    "NCCL_GDR_FLUSH_DISABLE", "NCCL_GIN_ENABLE",
    "NCCL_GIN_ERROR_QUERY_SEC", "NCCL_GIN_GDAKI_MAX_DEST_RD_ATOMIC",
    "NCCL_GIN_GDAKI_MAX_QP_RD_ATOMIC", "NCCL_GIN_GDAKI_NIC_HANDLER",
    "NCCL_GIN_GDAKI_QP_DEPTH", "NCCL_GIN_IB_OOO_OPT", "NCCL_GIN_IB_TC",
    "NCCL_GIN_NCONNECTIONS", "NCCL_GIN_PLUGIN",
    "NCCL_GIN_PLUGIN_REF_COUNT", "NCCL_GIN_PROXY_NTHREADS",
    "NCCL_GIN_PROXY_POLL_BATCH", "NCCL_GIN_PROXY_QUEUE_SIZE",
    "NCCL_GIN_TYPE", "NCCL_GRAPH_DUMP_FILE", "NCCL_GRAPH_DUMP_FILE_RANK",
    "NCCL_GRAPH_FILE", "NCCL_GRAPH_HELPER_DISABLE",
    "NCCL_GRAPH_MIXING_SUPPORT", "NCCL_GRAPH_REGISTER",
    "NCCL_GRAPH_STREAM_ORDERING", "NCCL_GROUP_CUDA_STREAM",
    "NCCL_HIER_CE_COLL_NUM_CTX", "NCCL_HOSTID", "NCCL_IBVERBS_LIB",
    "NCCL_IB_ADAPTIVE_ROUTING", "NCCL_IB_ADDR_FAMILY",
    "NCCL_IB_ADDR_RANGE", "NCCL_IB_AR_THRESHOLD", "NCCL_IB_DATA_DIRECT",
    "NCCL_IB_DEVICE_PCI_ORDER", "NCCL_IB_DISABLE", "NCCL_IB_ECE_ENABLE",
    "NCCL_IB_EVENT_BASED_LB", "NCCL_IB_EVENT_BASED_LB_REMOTE",
    "NCCL_IB_FIFO_TC", "NCCL_IB_GID_INDEX", "NCCL_IB_MERGE_NICS",
    "NCCL_IB_MERGE_VFS", "NCCL_IB_MQP_RETRY_ALL", "NCCL_IB_MQP_RETRY_CNT",
    "NCCL_IB_MQP_RETRY_SLEEP_MSEC", "NCCL_IB_OOO_RQ",
    "NCCL_IB_PCI_RELAXED_ORDERING", "NCCL_IB_PKEY", "NCCL_IB_PKEY_VALUE",
    "NCCL_IB_PREPOST_RECEIVE_WORK_REQUESTS", "NCCL_IB_QPS_PER_CONNECTION",
    "NCCL_IB_QUERY_PORT_SPEED", "NCCL_IB_RECEIVER_SIDE_MATCHING_SCHEME",
    "NCCL_IB_RESILIENCY_PORT_FAILOVER",
    "NCCL_IB_RESILIENCY_PORT_FAILOVER_MAX_ATTEMPTS",
    "NCCL_IB_RESILIENCY_PORT_FAILOVER_PROBE_DELAY",
    "NCCL_IB_RESILIENCY_PORT_RECOVERY",
    "NCCL_IB_RESILIENCY_PORT_RECOVERY_ACK_TIMEOUT",
    "NCCL_IB_RESILIENCY_PORT_RECOVERY_ALIVE_MSG_BATCH_INTERVAL",
    "NCCL_IB_RESILIENCY_PORT_RECOVERY_ALIVE_MSG_BATCH_SIZE",
    "NCCL_IB_RESILIENCY_PORT_RECOVERY_ALIVE_MSG_SEQUENCE_SIZE",
    "NCCL_IB_RESILIENCY_PORT_RECOVERY_ALIVE_MSG_TIMEOUT",
    "NCCL_IB_RESILIENCY_PORT_RECOVERY_ATTEMPTS_MAX",
    "NCCL_IB_RESILIENCY_PORT_RECOVERY_START_DELAY", "NCCL_IB_RETRY_CNT",
    "NCCL_IB_RETURN_ASYNC_EVENTS", "NCCL_IB_ROCE_VERSION_NUM",
    "NCCL_IB_ROUTABLE_FLID_GID_INDEX", "NCCL_IB_SL",
    "NCCL_IB_SPLIT_DATA_ON_QPS", "NCCL_IB_SUBNET_AWARE_ROUTING",
    "NCCL_IB_SUBNET_PREFIX_LEN", "NCCL_IB_TC", "NCCL_IB_TIMEOUT",
    "NCCL_IB_USE_INLINE", "NCCL_IB_WARN_RAIL_LOCAL",
    "NCCL_IB_WQE_LATENCY_REPORT", "NCCL_IB_WQE_LATENCY_THRESHOLD_NS",
    "NCCL_IGNORE_COLLNET_MISMATCH", "NCCL_IGNORE_CPU_AFFINITY",
    "NCCL_IGNORE_DISABLED_P2P", "NCCL_IGNORE_NET_MISMATCH",
    "NCCL_IPC_USE_ABSTRACT_SOCKET", "NCCL_L1_SHARED_MEMORY_CARVEOUT",
    "NCCL_LAUNCH_MODE", "NCCL_LAUNCH_ORDER_IMPLICIT",
    "NCCL_LAUNCH_RACE_FATAL", "NCCL_LEGACY_CUDA_REGISTER",
    "NCCL_LL128_BUFFSIZE", "NCCL_LL128_C2C", "NCCL_LL128_NTHREADS",
    "NCCL_LL_BUFFSIZE", "NCCL_LOCAL_REGISTER", "NCCL_LSA_TEAM_SIZE",
    "NCCL_MAX_CTAS", "NCCL_MAX_NCHANNELS", "NCCL_MAX_NRINGS",
    "NCCL_MAX_P2P_NCHANNELS", "NCCL_MEM_SYNC_DOMAIN", "NCCL_MIN_CTAS",
    "NCCL_MIN_NCHANNELS", "NCCL_MIN_NRINGS", "NCCL_MIN_P2P_NCHANNELS",
    "NCCL_MLOPART_RDMA_ENABLE", "NCCL_MNNVL_CLIQUE_ID",
    "NCCL_MNNVL_CROSS_CLIQUE", "NCCL_MNNVL_ENABLE",
    "NCCL_MNNVL_RAIL_PER_HOST", "NCCL_MNNVL_SCATTER_NETS_ENABLE",
    "NCCL_MNNVL_UUID", "NCCL_MULTI_RANK_GPU_ENABLE",
    "NCCL_MULTI_SEGMENT_REGISTER", "NCCL_NCHANNELS_PER_NET_PEER",
    "NCCL_NET", "NCCL_NETDEVS_POLICY", "NCCL_NET_DISABLE_INTRA",
    "NCCL_NET_FORCE_FLUSH", "NCCL_NET_FORCE_MERGE", "NCCL_NET_GDR_C2C",
    "NCCL_NET_GDR_LEVEL", "NCCL_NET_GDR_MLOPART", "NCCL_NET_GDR_READ",
    "NCCL_NET_MERGE_LEVEL", "NCCL_NET_MERGE_POLICY",
    "NCCL_NET_OPTIONAL_RECV_COMPLETION", "NCCL_NET_OVERHEAD",
    "NCCL_NET_PLUGIN", "NCCL_NET_PLUGIN_REF_COUNT",
    "NCCL_NET_SHARED_BUFFERS", "NCCL_NET_SHARED_COMMS", "NCCL_NO_CACHE",
    "NCCL_NSOCKS_PERTHREAD", "NCCL_NTHREADS", "NCCL_NUM_RMA_CTX",
    "NCCL_NUM_RMA_INT_CTX", "NCCL_NVB_DISABLE", "NCCL_NVB_PRECONNECT",
    "NCCL_NVLINK_UTIL_CENTRIC_SCHED_ENABLE", "NCCL_NVLSTREE_MAX_CHUNKSIZE",
    "NCCL_NVLS_CHUNKSIZE", "NCCL_NVLS_ENABLE", "NCCL_NVLS_NCHANNELS",
    "NCCL_NVTX_DISABLE", "NCCL_OOB_NET_ENABLE", "NCCL_OOB_NET_IFNAME",
    "NCCL_P2P_DIRECT_DISABLE", "NCCL_P2P_DISABLE", "NCCL_P2P_EPOCH_ENABLE",
    "NCCL_P2P_LEVEL", "NCCL_P2P_LL_THRESHOLD", "NCCL_P2P_MAX_PEERS",
    "NCCL_P2P_NET_CHUNKSIZE", "NCCL_P2P_NVL_CHUNKSIZE",
    "NCCL_P2P_PCI_CHUNKSIZE", "NCCL_P2P_PER_CHANNEL_NET_BW",
    "NCCL_P2P_PER_CHANNEL_REG_NET_BW", "NCCL_P2P_PXN_LEVEL",
    "NCCL_P2P_READ_ENABLE", "NCCL_P2P_SCHEDULE_GROUP_SIZE",
    "NCCL_P2P_USE_CUDA_MEMCPY", "NCCL_PARAM_DUMP_ALL", "NCCL_PAT_ENABLE",
    "NCCL_PROFILER_PLUGIN", "NCCL_PROGRESS_APPENDOP_FREQ", "NCCL_PROTO",
    "NCCL_PROXY_APPEND_BATCH_SIZE", "NCCL_PROXY_CPUSET",
    "NCCL_PROXY_DUMP_SIGNAL", "NCCL_PXN_C2C", "NCCL_PXN_DISABLE",
    "NCCL_RAS_ADDR", "NCCL_RAS_ENABLE", "NCCL_RAS_TIMEOUT_FACTOR",
    "NCCL_REPORT_CONNECT_PROGRESS", "NCCL_RMA_DISABLE",
    "NCCL_RMA_EAGER_INIT", "NCCL_RMA_MULTI_CTX_THRESHOLD",
    "NCCL_RMA_PLUGIN", "NCCL_RMA_PLUGIN_REF_COUNT",
    "NCCL_RMA_PROXY_DUMP_SIGNAL", "NCCL_RMA_PROXY_QUEUE_SIZE",
    "NCCL_RUNTIME_CONNECT", "NCCL_RUN_DIAGNOSTICS",
    "NCCL_RUN_RAS_DIAGNOSTICS", "NCCL_SET_CPU_STACK_SIZE",
    "NCCL_SET_STACK_SIZE", "NCCL_SET_THREAD_NAME",
    "NCCL_SHADOW_MEMPOOL_MAX_SIZE", "NCCL_SHM_DISABLE",
    "NCCL_SHM_LOCALITY", "NCCL_SINGLE_PROC_MEM_REG_ENABLE",
    "NCCL_SOCKET_FAMILY", "NCCL_SOCKET_IFNAME", "NCCL_SOCKET_INLINE",
    "NCCL_SOCKET_MAGIC", "NCCL_SOCKET_MIN_TASKSIZE",
    "NCCL_SOCKET_NTHREADS", "NCCL_SOCKET_POLL_TIMEOUT_MSEC",
    "NCCL_SOCKET_RCVBUF", "NCCL_SOCKET_RETRY_CNT",
    "NCCL_SOCKET_RETRY_SLEEP_MSEC", "NCCL_SOCKET_SNDBUF",
    "NCCL_SYM_CE_THRESHOLD", "NCCL_SYM_CTAS",
    "NCCL_SYM_GIN_KERNELS_ENABLE", "NCCL_SYM_KERNEL",
    "NCCL_SYM_NOWIN_ENABLE", "NCCL_SYM_REUSE_SYSMEM_HANDLES",
    "NCCL_SYM_RS_GIN_CHUNK_SIZE", "NCCL_SYM_TMA_ENABLE",
    "NCCL_THREAD_THRESHOLDS", "NCCL_TOPO_DUMP_FILE",
    "NCCL_TOPO_DUMP_FILE_RANK", "NCCL_TOPO_FILE",
    "NCCL_TOPO_SCATTER_START_NET", "NCCL_TOPO_SPLIT_MLOPART",
    "NCCL_TUNER_PLUGIN", "NCCL_UID_STAGGER_RATE",
    "NCCL_UID_STAGGER_THRESHOLD", "NCCL_UNPACK_DOUBLE_NCHANNELS",
    "NCCL_WARN_ENABLE_DEBUG_INFO", "NCCL_WIN_ENABLE", "NCCL_WIN_STRIDE",
    "NCCL_WORK_ARGS_BYTES", "NCCL_WORK_FIFO_BYTES",
})


def parse_nccl_env(text: str | None) -> dict[str, str]:
    """`NCCL_PROTO=LL,NCCL_MIN_NCHANNELS=2` -> a dict. Raises on anything else.

    Operator text, so it is parsed strictly rather than forgivingly: a typo
    that produced an empty dict would launch with no tuning at all and look
    exactly like a launch that was tuned.
    """
    out: dict[str, str] = {}
    for piece in (text or "").split(","):
        piece = piece.strip()
        if not piece:
            continue
        if "=" not in piece:
            raise ValueError(
                f"NCCL setting {piece!r} is not NAME=VALUE"
            )
        name, value = piece.split("=", 1)
        name, value = name.strip(), value.strip()
        if not name or not value:
            raise ValueError(f"NCCL setting {piece!r} has an empty name or value")
        if not _NCCL_VALUE_SAFE.match(value):
            # Same grammar rule as _EXTRA_ARG_SAFE: this becomes an env pair
            # in the container's env file, so a value carrying a quote, a
            # space or a newline is refused at the door rather than escaped.
            raise ValueError(
                f"NCCL value {value!r} for {name} is not a bare token; "
                f"letters, digits, and ,._:+-/ only"
            )
        out[name] = value
    return out


def nccl_env_refusal(
    runtime: str, nccl_env: Mapping[str, str] | None, *, world_size: int = 1
) -> str | None:
    """Why this runtime cannot be told these NCCL settings, or None.

    Asked before a launch rather than discovered by one, exactly like
    `speculative_refusal`, `graph_capture_refusal` and `kv_cache_dtype_refusal`.

    Three refusals, and the first is the one that matters. NCCL reads its
    environment once at communicator init and silently ignores a name it does
    not know -- there is no warning and no failure -- so a misspelled variable
    is a launch that reports as tuned and is not. `NCCL_TUNABLES` is the
    image's own table, so this catches it at the door.
    """
    if not nccl_env:
        return None
    spec = spec_for(runtime)
    if not spec.shards:
        return (
            f"the {runtime} runtime runs a single process and opens no NCCL "
            f"communicator, so {', '.join(sorted(nccl_env))} would be set in "
            f"its environment and read by nothing"
        )
    unknown = sorted(k for k in nccl_env if k not in NCCL_TUNABLES)
    if unknown:
        return (
            f"{', '.join(unknown)} is not read by the NCCL in this image "
            f"(2.31.2, {len(NCCL_TUNABLES)} variables). NCCL ignores an "
            f"unknown name without warning, so the launch would report as "
            f"tuned and run with the defaults"
        )
    if world_size <= 1:
        return (
            f"a single-rank launch runs no collective, so "
            f"{', '.join(sorted(nccl_env))} would change nothing. Plan across "
            f"more than one rank, or drop the setting"
        )
    return None


def render_kv_cache_dtype(kv_dtype: str | None) -> str | None:
    """The `--kv-cache-dtype` value for a derate kv_dtype, or None for "don't".

    None means "pass no flag" -- the model's own dtype, which is what every
    launch does today. A value this build cannot serve raises rather than
    returning None, because silently falling back to the model default is
    precisely the bug this function exists to end: the fit gate would have
    sized the cache at half the bytes and approved a context the engine then
    cannot hold.
    """
    key = (kv_dtype or "auto").strip().lower()
    if key not in _KV_DTYPE_TO_VLLM:
        raise ValueError(
            f"kv_dtype {kv_dtype!r} has no --kv-cache-dtype this build can "
            f"request; the fit gate would size for it and the engine would "
            f"not honour it"
        )
    rendered = _KV_DTYPE_TO_VLLM[key]
    if rendered is not None and rendered not in VLLM_KV_CACHE_DTYPES:
        raise ValueError(
            f"kv_dtype {kv_dtype!r} renders as {rendered!r}, which this "
            f"image's CacheConfig does not accept"
        )
    return rendered


#: What `--quantization` accepts, read off the pinned image's own registry
#: rather than copied from documentation -- the same evidence rule
#: `VLLM_KV_CACHE_DTYPES` and `VLLM_ARCHITECTURES` follow, and for the same
#: reason: a name the image cannot load clears every gate and dies at load.
#:
#: Re-read it with:
#:   docker run --rm --entrypoint python3 <image> -c \
#:     "from vllm.model_executor.layers.quantization import QUANTIZATION_METHODS; \
#:      print(sorted(QUANTIZATION_METHODS))"
VLLM_QUANTIZATION_METHODS: frozenset[str] = frozenset({
    "auto_awq", "auto_gptq", "awq", "awq_marlin", "compressed-tensors",
    "deepseek_v4_fp8", "experts_int8", "fbgemm_fp8", "fp8", "fp8_per_block",
    "fp8_per_channel", "fp8_per_tensor", "fp_quant", "gpt_oss_mxfp4", "gptq",
    "gptq_marlin", "humming", "inc", "int8_per_channel_weight_only",
    "modelopt", "modelopt_fp4", "modelopt_mixed", "modelopt_mxfp8",
    "moe_wna16", "mxfp4", "mxfp8", "nvfp4_per_token", "online", "quark",
    "torchao",
})

#: derate's dtype key -> the runtime's `--quantization` name, or None for the
#: unquantized widths, which take no flag at all.
#:
#: Deliberately NOT all 33 schemes `contracts/quant.py` prices. This table is
#: what the operator may FORCE, and forcing is only meaningful where the
#: runtime has a loader that reads that packing:
#:
#:   * the GGUF ladder (21 of the 33) is llama.cpp's format. `resolver.py`
#:     already marks every GGUF variant unlaunchable, so a forced GGUF
#:     quantization is a launch nothing could serve.
#:   * `nf4` is bitsandbytes, and **`bitsandbytes` is not in this image's
#:     registry** -- read above, not assumed. Absent rather than mapped, so it
#:     refuses by name instead of dying at load.
#:   * `int8` is carried by checkpoints as compressed-tensors metadata rather
#:     than requested by a flag; there is no value here that forces it without
#:     claiming a packing the weights may not have.
_QUANT_TO_VLLM: dict[str, str | None] = {
    "fp32": None,
    "fp16": None,
    "bf16": None,
    "fp8": "fp8",
    "awq_int4": "awq",
    "gptq_int4": "gptq",
    "mxfp4": "mxfp4",
    "nvfp4": "modelopt_fp4",
}


def forceable_quantizations() -> tuple[str, ...]:
    """The derate dtype keys an operator may force, best quality first.

    Ordered by bytes per parameter so a picker reads as a ladder rather than
    as a dictionary. The three unquantized widths are in it: choosing one is
    a real answer ("serve this checkpoint as it ships") and it renders no
    flag.
    """
    return tuple(
        sorted(_QUANT_TO_VLLM, key=lambda k: -BYTES_PER_PARAM[k])
    )


def render_quantization(dtype: str | None) -> str | None:
    """The `--quantization` value for a derate dtype, or None for "don't".

    None means "pass no flag" -- the runtime reads the packing off the
    checkpoint, which is what every launch does today. A scheme this build
    cannot request RAISES rather than returning None, for the reason
    `render_kv_cache_dtype` raises: forcing a scheme re-prices the WEIGHTS,
    so the fit gate has already answered at that width, and falling back to
    the checkpoint's own would be the `--kv-cache-dtype` bug again with a
    bigger term.
    """
    key = (dtype or "").strip().lower()
    if key in ("", "auto", "model", "none"):
        return None
    if key not in _QUANT_TO_VLLM:
        raise ValueError(
            f"quantization {dtype!r} cannot be forced by this build, so the "
            f"runtime would load this repository's own weights at their real "
            f"precision while the fit check budgeted for something smaller. "
            f"Forceable: {', '.join(forceable_quantizations())}. A GGUF "
            f"scheme is a file, not a flag: name it as hf://owner/repo/file.gguf "
            f"(llamacpp serves it, and vLLM from an image with vllm-gguf-plugin); "
            f"nf4 needs a bitsandbytes loader this image does not carry. For "
            f"those, pass that quantization's own repository id as model_id "
            f"-- it is a different repository, not a flag"
        )
    rendered = _QUANT_TO_VLLM[key]
    if rendered is not None and rendered not in VLLM_QUANTIZATION_METHODS:
        raise ValueError(
            f"quantization {dtype!r} renders as {rendered!r}, which this "
            f"image's quantization registry does not hold"
        )
    return rendered


def quantization_refusal(runtime: str, dtype: str | None) -> str | None:
    """Why this runtime cannot be told to use *dtype*, or None.

    Asked before a launch rather than discovered by one, exactly like
    `speculative_refusal`, `graph_capture_refusal` and
    `kv_cache_dtype_refusal`.

    It REFUSES rather than dropping, and that is the whole point. A flag an
    engine's table does not have could be dropped in silence -- which would be
    survivable for a launch-only option and is not survivable here:
    `BYTES_PER_PARAM` differs by 3.5x
    between bf16 and nvfp4, so the gate has already approved a plan at the
    forced width. Dropped, the engine loads the checkpoint's own packing and
    the approved budget is wrong by that factor.
    """
    key = (dtype or "").strip().lower()
    if key in ("", "auto", "model", "none"):
        return None
    try:
        rendered = render_quantization(key)
    except ValueError as exc:
        return str(exc)
    if rendered is None:
        return None
    spec = spec_for(runtime)
    if not spec.quantization_arg:
        return (
            f"the {runtime} runtime is not told its weight quantization by "
            f"this build, so quantization={dtype!r} would silently not reach "
            f"the launch command -- and the fit gate has already priced the "
            f"weights at that width, so the launch would be budgeted for a "
            f"checkpoint it is not going to load"
        )
    return None


def kv_cache_dtype_refusal(
    runtime: str, kv_dtype: str | None, *, qwen4: bool = False
) -> str | None:
    """Why this runtime cannot be told to use *kv_dtype*, or None.

    Asked before a launch rather than discovered by one, exactly like
    `speculative_refusal` and `graph_capture_refusal`.

    This one is worse than those two if it goes unasked, because it is not
    merely ignored -- it is ignored AFTER the fit gate has already believed
    it. A request for fp8 halves `kv_bytes_per_token`, so the gate approves a
    context it would otherwise refuse, passes the halved budget through
    `--kv-cache-memory-bytes`, and the engine then fills that budget with
    fp16 entries. No OOM, no error: the operator silently gets half the
    context the gate promised.
    """
    key = (kv_dtype or "auto").strip().lower()
    if key in ("", "auto", "model", "none"):
        return None
    try:
        rendered = render_kv_cache_dtype(key)
    except ValueError as exc:
        return str(exc)
    if rendered is None:
        return None
    spec = spec_for(runtime)
    if qwen4 and runtime == "sglang" and rendered == "fp8":
        # The SGLang Qwen4 recipe renders `--kv-cache-dtype fp8_e4m3` itself.
        return None
    if not spec.kv_cache_dtype_arg:
        return (
            f"the {runtime} runtime is not told its KV cache dtype by this "
            f"build, so kv_dtype={kv_dtype!r} would silently not reach the "
            f"launch command -- and the fit gate has already sized the cache "
            f"as if it had, so the launch would get half the context it was "
            f"approved for"
        )
    return None


def saved_dir(spec: EngineSpec, model_id: str, revision: str | None, engine_version: str) -> str:
    """Where a function keeps what outlives its container (ds4's saved chats):
    apart for each pinned engine version, like `cache_env_for` (ds4 has no pin,
    so its builds share one), and for each file at each commit. It holds the
    repository's own cache folder name, so `modelcache.delete` finds it. Every
    engine container on the machine mounts this cache as the same user."""
    repo, file = model_id.split("/")[:2], model_id.split("/")[2:]
    return "/".join((RUNTIME_CACHE_DIR, spec.name, engine_version or "unpinned", "models--" + "--".join(repo),
                     *file, (revision or "unpinned")[:12]))


def cache_env_for(
    spec: EngineSpec, model_id: str, engine_version: str
) -> tuple[tuple[str, str], ...]:
    """`spec.cache_env`, keyed by engine version and model when the runtime
    COMPILES: `.../vllm/<version>/<model>`, `.../sglang/<version>/inductor/
    <model>`. The version sits right under the engine's directory because that
    is the tree `imagejobs.prune_runtime_cache` removes by, so a pin change
    never loads an Inductor/Triton tree built by another build and the
    previous version's survives for a rollback. An empty version is `unpinned`.

    A runtime with `cache_per_model=False` gets its paths back unchanged: the
    tts voice library and llama.cpp's download cache are DATA, not compiled
    artifacts -- a reference clip recorded under one vLLM build is wanted under
    the next, and versioning it would make a pin change empty the voice list.
    """
    if not spec.cache_per_model:
        return spec.cache_env
    version = engine_version or "unpinned"
    text = "".join(c if c.isalnum() else "-" for c in model_id.lower())
    slug = text.strip("-")[:64] or "model"
    prefix = RUNTIME_CACHE_DIR + "/"
    out = []
    for name, path in spec.cache_env:
        engine_dir, _, rest = path[len(prefix):].partition("/")
        parts = [p for p in (prefix + engine_dir, version, rest, slug) if p]
        out.append((name, "/".join(parts)))
    return tuple(out)


#: The JSON `--speculative-config` may contain, as a whole-string grammar. An
#: allowlist, for the same reason `command._COMMAND_SAFE` is one: a flat JSON
#: object of bare keys mapping to quoted words and integers, which is all
#: `render_speculative_config` can produce; a model id's class is exactly
#: `_COMMAND_SAFE`'s, a repository name that reaches a command line.
_SPECULATIVE_CONFIG_SAFE = re.compile(
    r'\A\{"[a-z_]+": (?:"[A-Za-z0-9/.~][A-Za-z0-9._:/~-]*"|\d+)'
    r'(?:, "[a-z_]+": (?:"[A-Za-z0-9/.~][A-Za-z0-9._:/~-]*"|\d+))*\}\Z'
)


def speculative_refusal(runtime: str, method: str, *, qwen4: bool = False) -> str | None:
    """Why this runtime cannot be told to speculate, or None.

    Asked before a launch rather than discovered by one, exactly like
    :func:`sharding_refusal`. A runtime with no flag for this would otherwise
    pass every gate -- the fit arithmetic charged the draft's memory and the
    memory is genuinely there -- and then serve at the ordinary rate while the
    screen said it was speculating, which is the failure nobody notices.
    """
    spec = spec_for(runtime)
    if spec.speculative_config_arg:
        return None
    if qwen4 and runtime == "sglang" and method == "dflash":
        # The SGLang Qwen4 recipe renders its own DFlash block
        # (engines/sglang/qwen4.py); nothing else on SGLang speculates.
        return None
    return (
        f"the {runtime} runtime is not told about speculative decoding by this "
        f"build, so a launch with {method} would start and then decode one "
        f"token per step with the draft's memory still charged against it; "
        f"serve this on vllm, or launch without speculative decoding"
    )


def render_speculative_config(
    method: str, num_speculative_tokens: int, model: str | None = None
) -> str:
    """The JSON `vllm serve --speculative-config` takes, built from its parts.

    *method* must already be one of the contract's ``SpeculativeMethod``
    spellings and *num_speculative_tokens* an int; both are checked again here
    rather than trusted, and the check is on the RENDERED result, not on the
    inputs: that is the string that reaches the engine, and validating
    anything else leaves a gap between what was approved and what runs.

    *model* is the head's own repository, for a method whose draft ships
    separately from the target. It is the one field here that carries operator
    text, so it goes through the model-id grammar first -- the same one
    `shape.model_id` passes -- and then through the whole-string check.
    """
    from backend.contracts.plan import SpeculativeMethod

    # Raises on anything not in the enum. The enum is the allowlist -- there is
    # deliberately not a second copy of these names here.
    name = SpeculativeMethod(method).value
    body: dict[str, Any] = {"method": name}
    if model:
        from .command import _check_command_safe  # deferred: command.py imports this module

        _check_command_safe(model, "speculative.model")
        body["model"] = model
    body["num_speculative_tokens"] = int(num_speculative_tokens)
    rendered = json.dumps(body, separators=(", ", ": "))
    if not _SPECULATIVE_CONFIG_SAFE.match(rendered):
        raise ValueError(
            "refusing to substitute %r into the launch command: it is not the "
            "flat JSON object this flag is allowed to carry" % rendered
        )
    return rendered


def render_cudagraph_capture_sizes(sizes: Sequence[int]) -> str:
    """The space-separated list `--cudagraph-capture-sizes` takes.

    Every element is re-validated here rather than trusted, same reasoning as
    `render_speculative_config`: a positive, strictly ascending int is what
    vLLM's own flag documents as sane (a captured graph is size-specific, and
    the runtime derives `max_cudagraph_capture_size` from the largest entry).
    Nothing here can carry a shell metacharacter once every element has gone
    through `int()` -- there is no whole-string grammar to check because
    there is no string surface for one to close over, unlike the JSON
    `render_speculative_config` builds.
    """
    if not sizes:
        raise ValueError("cudagraph_capture_sizes must not be empty")
    ints = [int(s) for s in sizes]
    if any(n <= 0 for n in ints):
        raise ValueError(
            "cudagraph_capture_sizes must be positive integers, got %r" % (ints,)
        )
    if ints != sorted(set(ints)):
        raise ValueError(
            "cudagraph_capture_sizes must be strictly ascending with no "
            "duplicates, got %r" % (ints,)
        )
    return " ".join(str(n) for n in ints)


def graph_capture_refusal(
    runtime: str, enforce_eager: bool, cudagraph_capture_sizes: Sequence[int] | None
) -> str | None:
    """Why this runtime cannot be told to change CUDA graph capture, or None.

    Asked before a launch rather than discovered by one, exactly like
    `speculative_refusal` and `sharding_refusal`. A runtime with no flag for
    this would otherwise pass every gate, start, and silently keep its own
    default graph behavior while the request said otherwise -- the failure
    nobody notices, same shape as speculating with no draft flag.
    """
    spec = spec_for(runtime)
    if enforce_eager and not spec.enforce_eager_arg:
        return (
            f"the {runtime} runtime is not told to force eager execution by "
            f"this build, so enforce_eager would silently not reach the "
            f"launch command and the runtime would keep its own default "
            f"graph-capture behavior; launch without it, or serve this on "
            f"a runtime that supports it"
        )
    if cudagraph_capture_sizes and not spec.cudagraph_capture_sizes_arg:
        return (
            f"the {runtime} runtime is not told a trimmed CUDA graph capture "
            f"list by this build, so cudagraph_capture_sizes would silently "
            f"not reach the launch command and the runtime would keep its "
            f"own default capture sizes; launch without it, or serve this "
            f"on a runtime that supports it"
        )
    return None


#: A model id this runtime cannot be handed, and why.
#:
#: Same shape and the same reason as every other refusal in this module: the
#: question is asked before a launch rather than discovered by one.
def placement_refusal(
    runtime: str,
    node_id: str,
    addressable_memory: int,
    live_budget: int | None,
) -> str | None:
    """Why this runtime cannot be placed on this machine, or None.

    One function because there are two directions and six call sites, and for
    most of this project's life there was only one direction: every runtime
    needed a GPU, so `addressable_memory <= 0` answered the whole question and
    the answer was spelled out by hand wherever it was needed. A CPU runtime
    splits that into a pair, and a pair spelled out by hand in six places is a
    pair that disagrees within a month.

    The three cases:

    * a GPU runtime on a machine with no GPU memory -- the original refusal,
      unchanged, still the common one;
    * a host runtime on a machine that HAS a GPU. The reason is an accounting
      one and not a preference, which matters because a preference is not
      grounds for a refusal in this project. llama.cpp would RUN on such a
      machine -- slowly, on its CPU, and nothing would break. What derate
      cannot do is BUDGET it: `registry.allocatable_bytes` returns host memory
      only for `DeviceClass.CPU`, and a GPU figure for everything else, so the
      fit gate would compare a host-RAM demand against a GPU number. That is
      wrong in both directions -- it can approve a launch that exhausts RAM
      and refuse one that would have fitted.

      Two things follow. The refusal is about THIS BUILD rather than about
      llama.cpp, so it names what would have to change. And it is wider than
      it strictly needs to be: on a discrete-GPU box VRAM and host RAM are
      separate pools and a host-pool runtime there is perfectly budgetable --
      it is refused anyway, because `allocatable_bytes` has no branch that
      would answer for it. Narrowing that is a change to that function, not to
      this one;
    * a host runtime on a CPU machine nothing has sampled. A GPU node with no
      sample falls back to its nameplate, because a nameplate describes a real
      device. A CPU node has no nameplate -- `addressable_memory` is 0 and
      always will be -- so there is nothing to fall back TO, and the honest
      answer is to say the measurement is missing rather than invent a budget.
      This is the one place in derate where a missing live reading refuses
      instead of degrading, and it does so because degrading would mean
      fabricating.
    """
    spec = ENGINES.get(runtime)
    if spec is None:
        return None
    if spec.memory_pool == "host":
        if addressable_memory > 0:
            others = ", ".join(
                name for name, other in ENGINES.items()
                # One with a proved list is no general answer to "use another".
                if other.memory_pool == "gpu" and other.proved is None
            )
            return (
                f"the {runtime} runtime serves from host RAM, and derate only "
                f"measures host RAM on a machine with no GPU. On '{node_id}' the "
                f"fit gate would size this launch against GPU memory the server "
                f"never touches -- a budget for the wrong pool, which can approve "
                f"a launch that exhausts RAM as easily as refuse one that would "
                f"have fitted. Serve it on a machine with no GPU, or use one of "
                f"the GPU runtimes here ({others})."
            )
        if live_budget is None:
            return (
                f"Nothing has measured how much memory '{node_id}' has free, "
                f"and {runtime} is budgeted against that reading rather than "
                f"against a specification -- a machine with no GPU has no "
                f"memory figure to fall back on. Wait for it to report, or "
                f"check that its agent is running."
            )
        if live_budget <= 0:
            return (
                f"'{node_id}' reports no free memory to serve from right now. "
                f"It is a cluster member; it cannot carry this launch until "
                f"something on it releases memory."
            )
        return None
    if addressable_memory <= 0:
        return (
            f"The machine '{node_id}' reports no addressable GPU memory, so "
            f"{runtime} cannot be placed on it. It can still be a cluster "
            f"member; it cannot be a serving node for this runtime."
        )
    return None


def is_hub_gguf_blob(model_id: str) -> bool:
    """Whether this is derate's own post-resolve spelling for a hub GGUF blob.

    ``hf://owner/repo/file.gguf`` is what an operator passes and what the
    resolver is documented to take. It is NOT what comes back:
    ``ModelResolver.resolve_gguf_full`` sets ``name = f"{repo}/{filename}"``
    and drops the scheme, so every consumer downstream of a resolve sees
    ``owner/repo/file.gguf``.

    That mattered because two functions were written against the scheme and
    were both called with the resolved id -- `llamacpp_model_refusal` from
    `manager.launch` and the GGUF-to-container-path step that is now
    `prepare.gguf_container_path`. One refused every legitimate hub GGUF as a
    local path; the other declined to translate it. Same root cause, so one
    predicate rather than two copies of the same `startswith`.

    The test is deliberately narrow, because the thing it must not swallow is
    a genuine local path -- which also ends in ``.gguf`` and also has slashes.
    A hub reference has at least three segments (owner, repo, and a filename
    that may sit under a quant subdirectory) and does not begin with a path
    sigil. ``/home/me/x.gguf`` and ``./x.gguf`` are therefore not hub blobs
    and stay refusable; ``owner/repo-GGUF`` has two segments and no ``.gguf``
    suffix, so a plain repository id is untouched.
    """
    return _is_hub_gguf_blob(model_id)


def own_flags_refusal(runtime: str, extra_args: Sequence[str], custom_command: Sequence[str]) -> str | None:
    """An engine with a proved list is charged what one launch took, so a launch
    with any other flag is one nobody measured. ds4's also open a second port
    with no login (`--role coordinator --listen`)."""
    spec = ENGINES.get(runtime)
    if spec is None or spec.proved is None or not (extra_args or custom_command):
        return None
    field = "custom_command" if custom_command else "extra_args"
    return (f"{runtime} takes no flags of your own: what it needs was measured with derate's, and nothing says what "
            f"a launch with others takes. Leave {field} empty, or choose another engine.")


def llamacpp_model_refusal(runtime: str, model_id: str) -> str | None:
    """Refuse a model id that names a file on THIS machine, for a CPU launch.

    derate's resolver happily takes a local directory or a local ``.gguf``
    path, and for every question the resolver answers -- what shape is this,
    what does it weigh -- a local file is a perfectly good answer. A launch is
    a different question, and this is the one runtime where the difference
    bites: the container starts on the node the plan placed it on, which is
    the whole point of a CPU runtime (that node is a Pi, and this one is not).
    A path that resolves here names nothing there.

    The other runtimes do not need this said. They launch onto machines
    that are the same kind of machine as the coordinator, and every node
    downloads the repository itself before its container starts -- but
    nothing distributes a loose file the operator happens to have in a home
    directory, and no gate in this project has ever checked for one. So this
    refuses rather than
    launching something that fails at open() several minutes later, inside a
    container, on another machine.
    """
    if runtime != "llamacpp":
        return None
    name = model_id.strip()
    if (
        name.lower().endswith(".gguf")
        and not name.startswith("hf://")
        # ...and is not the scheme-less form the resolver hands back for a hub
        # blob, which this used to read as a local path and refuse. See
        # `is_hub_gguf_blob`: the caller is `manager.launch`, and it passes
        # `shape.model_id`, so this arm saw a resolved id every time.
        and not is_hub_gguf_blob(name)
    ):
        return (
            "llamacpp cannot launch %r: that is a path to a file on this "
            "machine, and the server starts on the node the plan placed it "
            "on. Name the repository it came from instead "
            "(owner/repo-GGUF:Q4_K_M, or hf://owner/repo/file.gguf) and the "
            "node will fetch it itself." % model_id
        )
    return None


def sharding_refusal(
    runtime: str,
    tensor_parallel: int,
    pipeline_parallel: int,
    expert_parallel: int = 1,
    data_parallel: int = 1,
) -> str | None:
    """Why these degrees cannot run on this runtime, or None.

    Asked before a launch rather than discovered by one. A single-process
    runtime handed TP=2 would otherwise pass the fit gate (the arithmetic is
    per-rank and a sharded model fits more easily, not less), commit two
    machines, start one server, and leave the second rank permanently absent
    -- and the deployment would sit in LAUNCHING until the health timeout,
    with nothing on screen naming the cause.

    A runtime that shards is refused nothing here: derate's own launcher
    starts every rank itself (``Drate_infrince/cluster.py``), so the pure
    data-parallel shape the external launcher this replaced could not bring
    up -- its cluster path waited for a torch master port a ``tp*pp == 1``
    plan never binds -- is an ordinary launch now.
    """
    spec = spec_for(runtime)
    if spec.shards:
        return None
    degrees = [
        ("tensor parallel", int(tensor_parallel)),
        ("pipeline parallel", int(pipeline_parallel)),
        # Neither can reach this runtime's command template at all -- there is
        # no expert_parallel_arg and no data-parallel flag -- so a degree above
        # 1 here is a decision that would evaporate between the plan on screen
        # and the process on the machine.
        ("expert parallel", int(expert_parallel)),
        ("data parallel", int(data_parallel)),
    ]
    named = [f"{label} {value}" for label, value in degrees if value > 1]
    if not named:
        return None
    return (
        "the %s runtime is one process holding one checkpoint and cannot "
        "shard a model, so %s is not a plan it can run. Serve this on a "
        "single node, or on a runtime that shards%s"
        % (
            spec.name, " and ".join(named),
            ", if one loads this file." if spec.proved is not None else
            " -- and note that the architectures %s loads are the ones no other "
            "runtime here can load at all." % spec.name,
        )
    )


# -- typed engine options ------------------------------------------------------

#: Static registry from vLLM 0.28.1rc1.dev462+g9ca97b28b; qwen4 additionally
#: verified in derate-local/qwen4-dflash:f8d35134 (vllm.parser.qwen4). Re-read:
#:   docker run --rm --entrypoint python3 <vllm image> -c 'from vllm.reasoning \
#:     import ReasoningParserManager as R; print(sorted(set(R.reasoning_parsers) \
#:     | set(R.lazy_parsers)))'
VLLM_REASONING_PARSERS: frozenset[str] = frozenset({
    "cohere_command3", "cohere_command4", "deepseek_r1", "deepseek_v3",
    "deepseek_v4", "ernie45", "gemma4", "glm45", "glm47", "granite", "holo2",
    "hunyuan_a13b", "hy_v3", "hy_v4", "inkling", "k2_horizon", "kimi_k2",
    "kimi_k3", "ling3", "mimo", "minimax_m2", "minimax_m2_append_think",
    "minimax_m3", "mistral", "muse_glimmer", "nemotron_v3", "olmo3",
    "openai_gptoss", "poolside_v1", "qwen3", "qwen4", "seed_oss", "step3", "step3p5",
})

#: What `--tool-call-parser` accepts, same image, same version. Re-read with:
#:   docker run --rm --entrypoint python3 <vllm image> -c 'from \
#:     vllm.entrypoints.openai.tool_parsers import ToolParserManager as T; \
#:     print(sorted(set(T.tool_parsers) | set(T.lazy_parsers)))'
VLLM_TOOL_CALL_PARSERS: frozenset[str] = frozenset({
    "apertus", "cohere_command3", "cohere_command4", "deepseek_v3",
    "deepseek_v31", "deepseek_v32", "deepseek_v4", "dots", "ernie45",
    "functiongemma", "gemma4", "gigachat3", "glm45", "glm47", "granite",
    "granite-20b-fc", "granite4", "hermes", "hunyuan_a13b", "hy_v3", "hy_v4",
    "inkling", "internlm", "jamba", "k2_horizon", "kimi_k2", "kimi_k3", "lfm2",
    "ling3", "llama3_json", "llama4_json", "llama4_pythonic", "longcat", "mimo",
    "minicpm5", "minimax_m2", "minimax_m3", "mistral", "muse_glimmer", "olmo3",
    "openai", "phi4_mini_json", "poolside_v1", "pythonic", "qwen3_coder",
    "qwen3_xml", "seed_oss", "step3", "step3p5", "xlam",
    # Added by the upstream f8d35134 nightly (0.35.0rc1.dev290), read off its
    # `vllm/tool_parsers/__init__.py` registry: `qwen4` is Qwen4's own, and
    # without it here a Qwen4 launch naming it was refused.
    "beam", "deepseek_v41", "ergo", "granite_toolcall_parser", "hf", "muse",
    "musespark", "plamo3", "qwen3_json", "qwen4", "ripple", "step5", "zaya",
    "zaya_xml",
})

#: The `--hf-overrides` key YaRN goes under. transformers 5.25.1 in the pinned
#: image (`python3 -c 'import transformers; print(transformers.__version__)'`);
#: from v5 the config field is `rope_parameters`, below it `rope_scaling`.
HF_ROPE_KEY = "rope_parameters"

#: Whole-string grammar for every JSON-valued engine flag. The rendered string
#: is one argv token of the container's command, so nothing here may carry a
#: quote but `"`, a space, or a `$`.
_ENGINE_JSON_SAFE = re.compile(r'^\{[A-Za-z0-9_":.,{}-]*\}$')


def _engine_json(obj: Mapping[str, Any]) -> str:
    rendered = json.dumps(obj, separators=(",", ":"), sort_keys=True)
    if not _ENGINE_JSON_SAFE.match(rendered):
        raise ValueError(
            "refusing to substitute %r into the launch command: it is not the "
            "JSON object this flag is allowed to carry" % rendered
        )
    return rendered


def engine_options_set_fields(options: EngineOptions) -> list[str]:
    """The names of every field set away from its default."""
    return [
        f.name
        for f in dataclasses.fields(EngineOptions)
        if getattr(options, f.name) != f.default
    ]


def engine_options_refusal(
    options: EngineOptions, runtime: str, *, world_size: int | None = None,
    model_id: str | None = None, sessions: int | None = None,
) -> str | None:
    """Why this runtime cannot be told these engine options, or None. With
    *model_id* and *sessions*, also why this launch cannot have its functions.

    Refused rather than dropped, like `kv_cache_dtype_refusal`. A non-empty
    `env` runs `nccl_env_refusal` too when *world_size* is given.
    """
    spec = spec_for(runtime)
    for name in engine_options_set_fields(options):
        if name == "functions":
            if not any(f.choices for f in spec.functions):
                return f"{spec.name} has no functions to choose between."
        elif name not in spec.engine_options_supported:
            return f"{name} is a vLLM option; {runtime} launches do not take it."
    if options.functions and (why := functions.refusal(spec, model_id, options.functions, sessions)):
        return why
    if options.env and world_size is not None:
        return nccl_env_refusal(runtime, dict(options.env), world_size=world_size)
    return None


def _engine_option_items(
    options: EngineOptions, *, original_window: int | None
) -> list[tuple[str, str | None]]:
    """(flag, value) in render order; value None for a bare flag."""
    items: list[tuple[str, str | None]] = []
    if options.reasoning_parser is not None:
        if options.reasoning_parser not in VLLM_REASONING_PARSERS:
            raise ValueError(
                f"{options.reasoning_parser} is not a reasoning parser in this "
                f"vLLM build; it has: {', '.join(sorted(VLLM_REASONING_PARSERS))}."
            )
        items.append(("--reasoning-parser", options.reasoning_parser))
    if options.tool_call_parser is not None:
        if options.tool_call_parser not in VLLM_TOOL_CALL_PARSERS:
            raise ValueError(
                f"{options.tool_call_parser} is not a tool-call parser in this "
                f"vLLM build; it has: {', '.join(sorted(VLLM_TOOL_CALL_PARSERS))}."
            )
        items.append(("--enable-auto-tool-choice", None))
        items.append(("--tool-call-parser", options.tool_call_parser))
    if options.prefix_caching is True:
        items.append(("--enable-prefix-caching", None))
    elif options.prefix_caching is False:
        items.append(("--no-enable-prefix-caching", None))
    if options.max_num_batched_tokens is not None:
        items.append(("--max-num-batched-tokens", str(int(options.max_num_batched_tokens))))
    if options.async_scheduling:
        items.append(("--async-scheduling", None))
    if options.limit_mm_per_prompt:
        items.append((
            "--limit-mm-per-prompt",
            _engine_json({k: int(v) for k, v in options.limit_mm_per_prompt}),
        ))
    for flag, gib in (("--mm-processor-cache-gb", options.mm_processor_cache_gb),
                      ("--cpu-offload-gb", options.cpu_offload_gb), ("--kv-offloading-size", options.kv_offload_gb)):
        if gib is not None:
            items.append((flag, format(float(gib), "g")))
    if options.cpu_offload_experts:
        items.append(("--cpu-offload-params", "experts"))
    if options.language_model_only:
        items.append(("--language-model-only", None))
    if options.rope_factor is not None:
        if not original_window:
            raise ValueError(
                "YaRN needs the model's trained window, and this config does "
                "not state max_position_embeddings."
            )
        if not options.rope_theta:  # vLLM would compute None ** positions
            raise ValueError("YaRN needs the model's own rope_theta, and this launch was recorded "
                             "without it. Plan the model again.")
        # vLLM reads the window as already stretched. The second key lifts the
        # tokenizer's own limit, which it applies after.
        window = int(original_window * options.rope_factor)
        items.append((
            "--hf-overrides",
            _engine_json({HF_ROPE_KEY: {
                "rope_type": "yarn",
                "rope_theta": float(options.rope_theta),
                "factor": float(options.rope_factor),
                "original_max_position_embeddings": int(original_window),
            }, "max_position_embeddings": window, "model_max_length": window}),
        ))
    if options.generation_overrides:
        items.append((
            "--override-generation-config",
            _engine_json({
                k: (int(v) if k == "top_k" else float(v))
                for k, v in options.generation_overrides
            }),
        ))
    return items


#: What SGLang's `--reasoning-parser` and `--tool-call-parser` accept, read
#: off `lmsysorg/sglang:qwen4` (0.5.24.dev1+gcd1dc28) with
#:   docker run --rm --entrypoint python3 <image> -c 'from sglang.srt.parser.\
#:     reasoning_parser import ReasoningParser as R; from sglang.srt.\
#:     function_call.function_call_parser import FunctionCallParser as F;\
#:     print(sorted(R.DetectorMap)); print(sorted(F.ToolCallParserEnum))'
#: SGLang spells several differently from vLLM (`deepseekv3`, `qwen` for
#: Qwen2.5/3's hermes-style calls), so the two lists are never shared.
SGLANG_REASONING_PARSERS: frozenset[str] = frozenset({
    "apertus2509", "beam", "cohere_command4", "deepseek-r1", "deepseek-v3",
    "deepseek-v4", "deepseek-v41", "dots", "ernie55", "flint", "gemma4",
    "gigachat35", "gigachat4", "glm45", "gpt-oss", "granite_thinking_parser",
    "hunyuan", "inkling", "interns1", "iquest_q1", "k2_horizon", "kimi", "kimi_k2",
    "kimi_k3", "ling3", "mimo", "minimax", "minimax-append-think", "minimax-m3",
    "mistral", "muse", "nanbeige", "nemotron_3", "poolside_v1", "qwen3",
    "qwen3-thinking", "qwen4", "response_template", "step3", "step3p5", "xing4_0",
})
SGLANG_TOOL_CALL_PARSERS: frozenset[str] = frozenset({
    "apertus2509", "beam", "cohere_command4", "deepseekv3", "deepseekv31",
    "deepseekv32", "deepseekv4", "deepseekv41", "dots", "ernie55", "flint", "gemma4",
    "gigachat3", "gigachat35", "gigachat4", "glm", "glm47", "gpt-oss",
    "granite_toolcall_parser", "hermes", "hunyuan", "inkling", "inkling2", "interns1",
    "iquest_q1", "k2_horizon", "kimi_k2", "kimi_k3", "lfm2", "ling3", "llama3", "mimo",
    "minicpm5", "minimax-m2", "minimax-m3", "mistral", "muse", "nanbeige",
    "poolside_v1", "pythonic", "qwen", "qwen3_coder", "qwen4", "response_template",
    "spark25", "step3", "step3p5", "trinity", "xing4_0",
})

def parser_lists(runtime: str) -> tuple[frozenset[str], frozenset[str]]:
    """(reasoning, tool-call) parser names *runtime* accepts; empty for one
    that takes neither."""
    if runtime == "vllm":
        return VLLM_REASONING_PARSERS, VLLM_TOOL_CALL_PARSERS
    if runtime == "sglang":
        return SGLANG_REASONING_PARSERS, SGLANG_TOOL_CALL_PARSERS
    return frozenset(), frozenset()


def _sglang_parser_items(options: EngineOptions) -> list[tuple[str, str | None]]:
    items: list[tuple[str, str | None]] = []
    for flag, name, known, what in (
        ("--reasoning-parser", options.reasoning_parser, SGLANG_REASONING_PARSERS, "reasoning"),
        ("--tool-call-parser", options.tool_call_parser, SGLANG_TOOL_CALL_PARSERS, "tool-call"),
    ):
        if name is None:
            continue
        if name not in known:
            raise ValueError(
                f"{name} is not a {what} parser in this SGLang build; it has: "
                f"{', '.join(sorted(known))}."
            )
        items.append((flag, name))
    return items


def render_engine_options(
    options: EngineOptions, *, original_window: int | None, runtime: str = "vllm"
) -> tuple[str, ...]:
    """The serve-command tokens for *options*, JSON values unquoted."""
    tokens: list[str] = []
    items = (_sglang_parser_items(options) if runtime == "sglang"
             else _engine_option_items(options, original_window=original_window))
    for flag, value in items:
        tokens.append(flag)
        if value is not None:
            tokens.append(value)
    return tuple(tokens)
