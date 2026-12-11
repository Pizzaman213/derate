# derate/vllm-gguf -- a vLLM image that can load GGUF.
#
# vLLM removed its in-tree GGUF loader (vllm-project/vllm#39583): in the
# 0.35 nightly derate runs, `gguf` is not a quantization method and
# model_executor/model_loader/gguf_loader.py is gone. GGUF now lives in
# vllm-project/vllm-gguf-plugin, an out-of-tree plugin registered through
# the `vllm.general_plugins` entry point. It ships CUDA kernels, so it is
# compiled here against the torch already in the base image -- a prebuilt
# wheel built against another torch would fail to import at engine start.
#
#     docker build -f docker/vllm-gguf.Dockerfile \
#         --build-arg BASE=derate-local/qwen4-dflash:f8d35134 \
#         --build-arg TORCH_CUDA_ARCH_LIST=12.1 \
#         -t derate-local/vllm-gguf:f8d35134 .
#
# TORCH_CUDA_ARCH_LIST is the GPU the image is for: 12.1 for GB10 (DGX
# Spark), 8.6 for an RTX 3090, 12.0 for an RTX 5090. The kernels are built
# for that one capability only, which keeps the build to minutes.
#
# The plugin loads into every vLLM process the image starts, GGUF or not,
# and leaves a non-GGUF model to vLLM's own loaders. derate tells the two
# apart by asking the image (resolver/imageprobe.py reports `gguf` among
# the quantization methods once the plugin's register() has run), never by
# the tag.

ARG BASE=derate-local/qwen4-dflash:f8d35134
FROM ${BASE}

# Pinned to a commit, not the 0.0.5 release: 0.0.5 (2026-08-10) predates the
# vLLM this is built on, and main carries the fixes for it.
ARG PLUGIN_REF=497542d12327a67f806345438238ea702cadd824
ARG TORCH_CUDA_ARCH_LIST=12.1
ARG MAX_JOBS=4

# One upstream fix applied on top, vllm-project/vllm-gguf-plugin#148 (open):
# this vLLM takes Qwen3_5Config / Qwen3_5MoeConfig from transformers and no
# longer ships vllm.transformers_utils.configs.qwen3_5, so the plugin's
# package-level import of it failed, `Failed to load plugin gguf` was logged,
# and every GGUF was then refused as "Invalid repository ID or local
# directory". Measured 2026-12-09 on this base. The replacement asserts it
# matched, so a plugin that has moved on fails the build instead of shipping
# unpatched. Drop it when #148 lands.
#
# --no-deps: the plugin depends on `vllm` and `torch`, and letting pip
# resolve them would replace the base image's own builds. --no-build-isolation
# compiles the extension against that same torch, which is the whole point.
RUN python3 - <<EOF
import io, pathlib, tarfile, urllib.request
url = "https://github.com/vllm-project/vllm-gguf-plugin/archive/${PLUGIN_REF}.tar.gz"
tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen(url).read())).extractall("/tmp/plugin", filter="data")
src = next(pathlib.Path("/tmp/plugin").iterdir())
src.rename("/tmp/plugin-src")
path = pathlib.Path("/tmp/plugin-src/vllm_gguf_plugin/weights_adapter/qwen3_5.py")
old = ("from vllm.transformers_utils.configs.qwen3_5 import Qwen3_5Config\n"
       "from vllm.transformers_utils.configs.qwen3_5_moe import Qwen3_5MoeConfig\n")
new = ("try:\n    from transformers import Qwen3_5Config, Qwen3_5MoeConfig\n"
       "except ImportError:\n"
       "    from vllm.transformers_utils.configs.qwen3_5 import Qwen3_5Config\n"
       "    from vllm.transformers_utils.configs.qwen3_5_moe import Qwen3_5MoeConfig\n")
text = path.read_text()
assert text.count(old) == 1, "vllm-gguf-plugin#148 no longer applies: check whether it landed"
path.write_text(text.replace(old, new))
EOF
RUN TORCH_CUDA_ARCH_LIST="${TORCH_CUDA_ARCH_LIST}" MAX_JOBS="${MAX_JOBS}" \
    pip install --no-cache-dir --no-deps --no-build-isolation /tmp/plugin-src \
    && rm -rf /tmp/plugin-src /tmp/plugin

# Prove the registration vLLM will look for, and that the package imports --
# the entry point alone was present in the build that failed to load. This
# is the plugin's Python side only: the compiled kernels need a GPU, so the
# probe on a node (resolver/imageprobe.py) is the full check.
# PYTHONDONTWRITEBYTECODE so the check bakes no .pyc in.
RUN PYTHONDONTWRITEBYTECODE=1 python3 -c "\
from importlib.metadata import entry_points; \
names = {e.name: e.value for e in entry_points(group='vllm.general_plugins')}; \
assert names.get('gguf') == 'vllm_gguf_plugin:register', names; \
import vllm_gguf_plugin.weights_adapter, vllm_gguf_plugin.config_parser; \
from vllm_gguf_plugin.weights_adapter import _ADAPTER_REGISTRY, get_weights_adapter; import gguf; \
assert gguf.MODEL_ARCH_NAMES and _ADAPTER_REGISTRY, 'imageprobe.gguf_model_types runs these'; \
print('vllm.general_plugins:', sorted(names))"
