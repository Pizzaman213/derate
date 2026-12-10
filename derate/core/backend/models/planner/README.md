# planner

Decides where a model runs: which engine, which machines, which GPUs, and how
it is split. One function, `place(ask, fit)`, in five rules.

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
   Machines are filled biggest first. Fit is the only memory arithmetic.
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
- **A new kind of machine:** if fit's `ranks_per_node` and the node's
  `rank_memory()` describe it, the planner already handles it.
- **A different default split:** change the `default` line in
  `shape.candidates`. It is one comparison.

The `reason` is shown verbatim (`Verbatim` in the UI): keep it one true
sentence. `rejected` lists the smaller shapes that did not fit.
