Captured container logs for F22: one `<engine>.log` from a healthy launch and
one `<engine>.fatal.log` holding the lines around the engine's own fatal
marker. `from_runtime_log(text, spec.markers)` must read `loading` then
`starting` off the first, a fraction where the engine has a `shards_re`, and
`fatal` off the second. An engine with no `<engine>.log` here is
`SKIP(no captured log: run --live --engine X)`, never a PASS.

| File | Where it came from |
|---|---|
| `vllm.log` | `GET /api/deployments/{id}/logs?tail=2000` of a green `--live --engine vllm` run, `Qwen/Qwen2.5-0.5B-Instruct` on `ghcr.io/pizzaman213/derate/vllm-audio:latest`, 2026-12-04 |
| `vllm.fatal.log` | the APIServer frame of a real config-error launch (`max_model_len` above the model's own), the lines `tests/unit/test_deploy.py` also pins |
| `llamacpp.log` | the agent's `workloads/<id>/r0.log` of a green `--live --engine llamacpp --direct` run, `ghcr.io/ggml-org/llama.cpp:server` pulled 2026-12-04 (note the renamed log sources: `server_run_i`, `server_on_li`) |
| `llamacpp.fatal.log` | `docker run --rm --entrypoint /app/llama-server <image> -m /nope/missing.gguf`, same image, same day |
| `tts.log` | a green `--live --engine tts` run, `Audio8/Audio8-TTS-Preview-0.6b` on the locally built tts image, 2026-12-04 |
| `tts.fatal.log` | a tts launch that died at load (`trust_remote_code` not set), same day |
| `sglang.log` | the agent's `workloads/<id>/r0.log` of a green `--live --engine sglang` run, `Qwen/Qwen2.5-0.5B-Instruct` on `scitrera/dgx-spark-sglang:0.5.9-t5`, 2026-12-04; the `api_key=` value in its `server_args=` line is redacted (sglang prints it) |
| `sglang.fatal.log` | `docker run ... -m sglang.launch_server --mem-fraction-static 0.012`, same image, same day: the scheduler's `Not enough memory` traceback and the `Received sigquit` line |
| `ds4.log` | a `ds4f-q2` start and its first answer on spark-26af, the image `docker/ds4.Dockerfile` builds, 2026-12-15 |
| `ds4.fatal.log` | `docker run --rm <image> ds4-server --cuda --model /nope/missing.gguf ...`, 2026-12-16 |

Recapture after an image bump by running `--live --engine <engine>` and copying
the log the way the table says; a marker that stops matching shows up here
first. **Redact the runtime key before committing**: an engine prints its own
arguments (sglang's `server_args=` line carries `api_key='...'`), and the key
the launch ran with must not land in the repository -- replace the value with
`<redacted>`. `tests/unit/test_Drate_infrince.py::test_no_captured_engine_log_carries_a_runtime_key`
fails on a fixture that still has one.
