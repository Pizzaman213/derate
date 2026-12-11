---
name: derate-planner
description: Use when changing where or how derate places a model -- models/planner (place, shapes, engine auto-pick), the budgets place() sizes on, /api/plan's reason sentence, the capacity ladder's placement, or Models > Advanced > Machines & split. Holds the goal, and the steps that prove a change on the Sparks and the 3090.
---

# derate planner upkeep

**The goal.** The operator names a model and gets a placement that launches,
with the fewest decisions, and every sentence about it is true. The planner
stays small enough to explain in one page: `models/planner/README.md` has
the five rules, why the old planner was replaced, the open work, and the rules
learned on hardware. Read it before you change anything.

A planner change is **done** when the plan, the launch and the screen agree
on real hardware: what the reason sentence says, what the verdict beside it
says, what the engine actually holds, and what the operator sees.

## Steps

1. **Read** `models/planner/README.md` through to its last section. Done when
   you can name which of the five rules your change touches.
2. **Change and pin.** Add or adjust a case in `tests/unit/test_place.py`
   against the real `FitCalculator`, asserting the exact `reason` text. Done
   when the new case fails without your change and passes with it.
3. **Static gates.** Done when every command below is green, or a failure is
   shown to fail the same way on `origin/dev`:
   - `python3 -m pytest -q tests/unit/test_place.py tests/unit/test_gateway.py tests/unit/test_live_memory.py tests/unit/test_gateway_models_api.py`
   - `python3 -m tests.model_sweep` and `python3 -m tests.Drate_infrince`
   - `cd derate/core/frontend && npm run typecheck`
4. **Launch on both beds** (the `derate-testbed` skill: the Sparks bed, and
   `bed3090.sh` for the 3090). Name no engine: the auto-pick is under test
   too. Done when each case reaches READY and answers `testbed.sh chat`, and
   the engine's own memory is at or under the gate's per-rank charge. To read
   that memory, match the container's pids (`docker top`) to
   `nvidia-smi --query-compute-apps`. Cases:
   - Sparks: one model on one machine; one with both Sparks named (`node_ids`),
     which must plan PP=2 across the two.
   - 3090: a safetensors model, and a GGUF, which must land on vLLM.
5. **Pictures.** For each state you changed, run
   `node derate/core/frontend/src/check/shoot.mjs OUT.png '/models/<id>?on=…&tp=…' --tab Advanced --open 'Machines & split' --log-plan`
   and open every PNG. A fresh bed opens every screen on the first-run
   wizard until `testbed.sh api POST /api/setup/complete` (`bed3090.sh up`
   does this itself). Done when, in each picture:
   - the reason sentence and the verdict agree (`--log-plan` prints both);
   - no field reads `undefined`;
   - every label says whose choice it shows.
6. **End gate.** Run `cd .omp && npm run validate` with the bed's login and
   key exported (`DERATE_CHECK_ORIGIN`, `DERATE_CHECK_ADMIN_USER/_PASSWORD`,
   `DERATE_CHECK_API_KEY` from the bed's state folder) and a model serving.
   Done when every step says PASS. Tear down both beds.

## What the beds have caught that tests did not

On 2026-12-10, after a green suite:

- A reason sentence that contradicted its own verdict: the budgets differed,
  so the planner judged against memory the gate didn't use.
- "Does not load gguf" next to a GGUF that was serving.
- "measured over undefined".
- "your degrees" on a page nobody had touched.

Each was visible only in a picture or a `--log-plan` line. Treat a new
picture with the same suspicion.

## Bed facts

- **Shared memory.** Spark memory is shared with peers' models. A trough on
  a busy node is not your launch's figure. "Degraded" with `memory_critical`
  is derate reacting correctly to someone else's load.
- **The 3090.** It has one 3090 Ti, about 7 GB of free disk and the operator's
  `derate` and `isaac-sim` containers. Delete any model you download for a
  test. `testbed.sh launch`'s memory trace reads the Sparks, never the 3090.
- **No second checkout.** Beds run this checkout's code: `testbed.sh
  sync-code` plus `restart` (Sparks), and `bed3090.sh sync` (3090), after
  every edit.
