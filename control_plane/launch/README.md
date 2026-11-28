# launch

Everything about starting an inference engine and checking it came up.

| Path | What it is |
|---|---|
| `engines/` | One `EngineSpec` per engine (vllm, sglang, llamacpp, tts) and the flag catalogue. Moved here from `control_plane/engines/`. |
| `protocol.py` | `LauncherAdapter`: the calls `deploy/manager.py` makes on whatever launches. `deploy/sparkrun.py::SparkrunAdapter` is the only implementation today. |

Planned, not here yet: `checks/` (canary, bound-port watchdog, verdict-vs-reality
diff, NCCL IB assertion) and a native launcher behind `DERATE_LAUNCHER`.

## The import rule

Nothing under `launch/` may import `deploy`, `gateway`, `resolver` or `registry`
at module level -- only the standard library and `contracts`. `deploy/__init__.py`
eagerly pulls in the manager, the sparkrun adapter and the event bus, so one
constant from there costs the whole launcher.

`launch/__init__.py` must stay empty of imports: importing
`control_plane.launch.engines` runs it first.

Callers go the other way: `deploy/` is meant to import from `launch/` (nothing
does yet). A check that needs something from `deploy/` is handed it as an
argument rather than importing it.

`tests/unit/test_engine_registry.py` enforces the forbidden-import half in a
fresh interpreter, for `launch`, `launch.engines` and `launch.protocol`. The
"standard library and `contracts` only" half is a convention, not a test.
