---
name: derate-vllm-gguf
description: Use when derate's vLLM image (ghcr.io/pizzaman213/derate/vllm-gguf, vllm-gguf-plugin) needs rebuilding or extending -- a new vLLM base, a new plugin commit, vllm-gguf-plugin#148 landing, a GPU generation with no catalog row, or a node that cannot pull vllm-gguf.
---

# derate's vLLM image upkeep

**The goal.** vLLM serves a GGUF the way it serves any checkpoint, with
nothing set by the operator. vLLM dropped its own GGUF loader, so derate's
vLLM is the vLLM image plus vllm-gguf-plugin, always. The first rows of
`models/Drate_infrince/engines/vllm/releases.json` name it:

- `vllm-gguf-gb10`: sm121, vLLM f8d35134 (Qwen4's build) plus the audio layer, named by digest;
- `vllm-gguf-sm86`: sm86, built over `vllm/vllm-openai:v0.35.0`.

`docker/README.md` ("`vllm-gguf.Dockerfile`") has the build lines and the
upstream fix it carries. `Drate_infrince/README.md` has the launch rules: base
repository, `--tokenizer`, projector, one rank.

**The rule that keeps it true.** A row claims only the compute capability its
build was compiled for. The plugin's kernels target one `TORCH_CUDA_ARCH_LIST`
per build, so a card no row covers falls through to upstream vLLM, which
cannot read a GGUF. That is a gap to close with a build and a row, never with
a wider range on an existing row.

## Branches

**Rebuild on a node.** It cannot pull the image, or the base or plugin moved.
Run the build line for that platform from `docker/README.md` on the node
itself. The Dockerfile copies nothing, so from a Spark:
`ssh <node> "docker build -t ghcr.io/pizzaman213/derate/vllm-gguf:<gb10|sm86> --build-arg BASE=… --build-arg TORCH_CUDA_ARCH_LIST=… -" < docker/vllm-gguf.Dockerfile`.
Done when the build's own last step prints `vllm.general_plugins: [... 'gguf' ...]`.

**A new GPU generation.** For example, a 5090 at sm120:

1. Build with that capability.
2. Add a row with `cc_min == cc_max ==` that capability, before the upstream rows.
3. Update the tests that pin row order (list below).

Done when `python3 -m tests.Drate_infrince` shows the new platform on the new
row, and a GGUF launch on that card passes the check below.

**Plugin or base moves.** Bump `PLUGIN_REF` or `BASE` in
`docker/vllm-gguf.Dockerfile`. If vllm-gguf-plugin#148 has landed, the
build's patch assert fails; delete the patch block and its comment. Then
rebuild on every node that serves vLLM.

**Publishing.** Pushed since 2026-12-10: `:gb10` (arm64) and `:sm86`
(amd64), with `:latest` the multi-arch index of the two. Check the package's
visibility before saying a node can pull it: `gh api
users/Pizzaman213/packages/container/derate%2Fvllm-gguf --jq .visibility`;
private means a node needs a `read:packages` login. After a rebuild, push
the node's build as its GPU tag and re-create the index; the commands are in
`docker/README.md`. Pushing is outward-facing: ask the operator first. Log in
through a throwaway `DOCKER_CONFIG` fed by `gh auth token` (needs
`write:packages`), never a saved docker login. Until a rebuild is pushed, the
node that built it is the only one running it.

## The check every branch ends on

Launch a hub GGUF with no engine named on a bed (the `derate-testbed` skill).
On the Sparks, use `hf://bartowski/Llama-3.2-1B-Instruct-GGUF/Llama-3.2-1B-Instruct-Q4_K_M.gguf`;
on the 3090, `hf://unsloth/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_K_M.gguf`. Done
when all of these hold:

- the plan's `runtime` is `vllm`;
- the deployment reaches READY and `testbed.sh chat` answers;
- the engine container's image is the catalog row's;
- `docker logs` shows ``Registered model loader `vllm_gguf_plugin.loader.GGUFModelLoader` `` and `load_format=gguf`;
- the Advanced tab's engine list shows a `gguf` chip on vLLM (it reads
  `support.gguf_runtimes()`, the image probe);
- on a GB10 rebuild, Qwen4 serves too: launch `RadixArk/Qwen4-35B-A3B-NVFP4` on
  the new image, reach READY and answer. Then put the new digest in the
  `vllm-gguf-gb10` row and in `engines/vllm/__init__.py`, and both of its ids
  (`docker image inspect {{.Id}}` and the pushed manifest's digest) in
  `fit/qwen4_cache.py::QWEN4_IMAGES`. Without the last, every Spark refuses Qwen4.

## Tests that pin the catalog's rows

When row order or the default changes, update these:

- `tests/unit/test_engine_pins.py`
- `tests/unit/test_engines_api.py`
- `tests/unit/test_launcher.py` (`IMAGE`)
- `tests/unit/test_node_arch.py`
- `tests/unit/test_deploy.py`
- `tests/unit/test_gateway.py` (the link-tuning image)
- `tests/Drate_infrince_data/EXPECTED.json`, through `python3 -m tests.Drate_infrince --regenerate`. Read the diff: it should be only the platforms you meant to move.

`tests/unit/test_qwen4_cache.py` fails when a machine's default is a build Qwen4
is not approved on.
