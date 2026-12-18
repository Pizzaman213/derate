# planner

Decides where a model runs: which engine, which machines, which GPUs, and how
it is split. One function, `place(ask, fit)`, in five rules.

## The goal

The operator names a model and gets a placement that launches, with no
decisions they did not choose to make, and every sentence about it is true
(CLAUDE.md, "What derate is for"). The planner is small on purpose: it
explains itself in this one page and changes in one place.

It replaced about 2,200 lines (PR #102, 2026-12-10). The old code counted
machines while fit counted GPUs, so a 2×5090 PC was planned as one rank with
an idle card. It ranked pipeline above tensor parallel, against the Spark-pair
measurement (TP 1.37–1.50× faster). Planner mode and operator mode were
separate paths, and the quant ladder judged a different placement from the
Serve verdict. A change that needs a cost model, a ranking or a prose
generator is that design coming back. A better default split comes from a
measurement (open work, below), not from a formula.

## The five rules

1. **The unit is a GPU slot.** A slot is one card on a multi-GPU PC, or the
   whole memory pool on a DGX Spark, a Jetson, a one-card PC or a CPU box
   (`fit.calculator.ranks_per_node`). Its budget is the node's live free
   memory for one rank, or its static ceiling when nothing has been sampled.
2. **The engine comes from the model.** With no engine named,
   `pick_engine` takes the first engine in `ENGINES` order that loads this
   architecture in this format and quantization and can run on a machine
   here. None can: one refusal names every engine and why.
3. **Fit sets the size.** Shapes are tried smallest first -- fewest machines,
   then fewest GPUs -- and the first one the fit gate passes is the plan.
   Machines are filled biggest first; one whose own memory the gate says cannot
   hold what is kept off the GPU is tried last. Fit is the only memory
   arithmetic, and it is asked with the charges `/api/plan` will be billed
   (`Ask.charges_on`), what earlier launches measured included.
4. **The split is tensor parallel inside a machine, pipeline across
   machines** (vLLM's own default), at the largest TP that divides both the
   attention and KV head counts. MoE models get expert parallel over the same
   TP ranks inside one machine.
5. **The operator's choices are constraints, not a second path.** Named
   machines are all used, in the order given (the first is the pipeline
   head). Named degrees are used exactly. `place` fills in only what is left.

Hard refusals, nothing else: degrees that cannot load (`check_degrees`), named
machines of mixed CPU architecture, named machines the degrees cannot fill.
Unlike GPUs are allowed; fit budgets every rank at the smallest card and says
so in its warnings. When no shape fits, the widest one comes back, and the fit
gate's refusal says what to change.

## Files

| File | What it owns |
|---|---|
| `place.py` | `Ask`, `place()`, the one-sentence `reason` |
| `shape.py` | legal TP, the order shapes are tried in, the operator's degree refusals |
| `slots.py` | machines in the order they are filled, slots per machine, CPU architecture |
| `engines.py` | `pick_engine`: which engine serves a model nobody chose an engine for |

## Changing it

- **A new engine:** add it to `Drate_infrince/engines/` with `shards` set.
  `pick_engine` and `place` read that; nothing here changes.
  What the planner needs from it is the next section.
- **A new kind of machine:** if fit's `ranks_per_node` and the node's
  `rank_memory()` describe it, the planner already handles it.
- **A different default split:** change the `default` line in
  `shape.candidates`. It is one comparison.

The `reason` is shown verbatim (`Verbatim` in the UI): keep it one true
sentence. `rejected` lists the smaller shapes that did not fit.

Prove a change with the `derate-planner` skill (`.omp/skills/derate-planner/`):
a launch on the Sparks and on the 3090, and a picture of each state it changes.

## What the planner needs from an engine

| The planner asks | Where the answer comes from | Without it |
|---|---|---|
| does it load this model? | `supported_by`: the image's own registry, or the engine's proved list | it is never picked, and the refusal says why |
| which machines can run it? | its release catalog, and `memory_pool` | it is refused on the rest by name |
| which splits are legal? | `shards`, and the model's own heads and layers | one GPU only |
| what will it hold in memory? | the fit gate, with the engine's own charges (`GateCharges`), or its measured peaks (`fit/proved.py`) | vLLM's overheads would be charged to it, so this is not optional |
| how many requests at once, when nobody says? | `default_max_seqs`, else up to half of the memory one request leaves | a number the engine serves badly |

When part of the model is read from disk while it answers (`disk_bytes`), the
reason says how much. "The fewest GPUs that hold this model" is otherwise not
true of a file three times the machine's memory.

What an engine gets back: one placement path, sized on the budgets the gate
judges with; one true sentence saying where it runs and why; and its place in
`ENGINES`, which is the order engines are tried in when the operator names none.
A new one goes last, so no model that worked before moves to it.

## Open work

- **llama.cpp on a GPU** (plan phase 4): a CUDA build with `--split-mode layer
  --tensor-split` across one machine's cards, so a GGUF fills a multi-GPU PC.
- **Measured shape** (phase 5): "Benchmark both shapes" stores a record keyed by
  GPU, link and model family, and `shape.candidates` prefers it over the
  default. The Spark pair should flip to TP and say `measured`.
- Not proved on hardware: multi-GPU PCs, 5090s, and TP across one machine's
  GPUs. `tests/unit/test_place.py` covers them; no rig here has them.

## Rules that used to live in CLAUDE.md

Each was found by launching through a test coordinator, after the unit tests
passed.

- **`place()` sizes on the gate's budgets.** Both callers (`_plan_and_fit`,
  `capacity_api._placer`) pass `livefit.drop_unbudgetable` output, as the gate
  does. With a zero-budget machine kept, the plan said "Nothing on these
  machines holds this model" beside a verdict that said fits.
- **One placement path.** `/api/plan`, restart and the capacity ladder all call
  `place()`. A second path is how the ladder and Serve came to disagree.
- **The reason says whose choice it is.** There are four cases in `_plan`: the
  planner's, "the machines you chose", "the degrees you set", and no fit.
  Anything resting on live memory says "right now". Pin each case with its
  exact text in `test_place.py`.
- **The screen's label follows where degrees came from.** `relaunch_request`
  carries the split the planner chose, so a page preloaded from the last run
  has degrees nobody typed. `MachinesSplit` says "from your last run", as the
  Setup bar does.
