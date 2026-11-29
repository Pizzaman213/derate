# launch

Everything about starting an inference engine and checking it came up.

| Path | What it is |
|---|---|
| `engines/` | One `EngineSpec` per engine (vllm, sglang, llamacpp, tts) and the flag catalogue. Moved here from `control_plane/engines/`. |
| `protocol.py` | `LauncherAdapter`: the calls `deploy/manager.py` makes on whatever launches. `deploy/sparkrun.py::SparkrunAdapter` is the only implementation today. |

`checks/` holds the launch-time checks the manager runs. Each is a small function over
what it is handed, returns `ok`, `failed` or `inconclusive`, and never raises for a
problem with the check itself:

| Check | When | What it does |
|---|---|---|
| `canary.py` | a text model is about to become READY | one `max_tokens=1` chat completion, retried once; refuses READY only on no answer or HTTP 5xx. A 4xx (base model, embedding) is inconclusive. Opt-in: `DeploymentManager(canary_fn=...)`, passed by `node.py`. Never follows a redirect, so the runtime key cannot leave the backend. |
| `watchdog.py` | while waiting for READY | the engine logged `Application startup complete` 90 s ago and the port still does not answer: fail now and stop the containers instead of waiting out the ready timeout. |
| `ibcheck.py` | multi-node, at READY | NCCL said `NET/IB : No device found`: emit `interconnect_degraded`. Does not refuse the launch. NCCL only prints either line at `NCCL_DEBUG=INFO`, so without it the answer is inconclusive. The event is on the bus only: no alert or screen consumes it yet. |

Not here yet: a verdict-vs-reality diff (needs a real engine startup log to write the
parser against, not a remembered one) and the native launcher with its
`DERATE_LAUNCHER` switch.

## The import rule

Nothing under `launch/` may import `deploy`, `gateway`, `resolver` or `registry`
at module level -- only the standard library and `contracts`. `deploy/__init__.py`
eagerly pulls in the manager, the sparkrun adapter and the event bus, so one
constant from there costs the whole launcher.

`launch/__init__.py` must stay empty of imports: importing
`control_plane.launch.engines` runs it first.

Callers go the other way: `deploy/manager.py` imports `launch.checks`. A check
that needs something from `deploy/` is handed it as an argument rather than
importing it (the canary is given a `post` callable, not `deploy.health`).

`tests/unit/test_engine_registry.py` and `tests/unit/test_launch_checks.py`
enforce the forbidden-import half in a fresh interpreter, for `launch`,
`launch.engines`, `launch.protocol` and every module in `launch.checks`. The
"standard library and `contracts` only" half is a convention, not a test.
