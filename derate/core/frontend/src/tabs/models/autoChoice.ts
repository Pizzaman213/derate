// What derate chose on the operator's behalf, and how the Serve pane says so.
//
// The server decides (`backend/models/autotune/`): the engine on `/api/plan`
// (`runtime` + `auto[]`), the weights on `/api/models/variants`
// (`recommended`, for a goal). This module only folds those answers into the
// lines the pane draws -- one per choice, its reason verbatim, and whether the
// reason rests on a benchmark taken here or on a rule -- so a verifier can pin
// what an operator reads without a browser. Plain and React-free: check.mjs
// bundles it with `platform: 'neutral'`.

import type { AutoChoice, Goal, VariantPick } from '../../api/autoTypes'

export interface AutoNote {
  /** What the line is about: `Engine` or `Weights`. */
  label: string
  value: string
  /** Verbatim from the server, or composed here when the page's own default
   *  (the repository you opened) stood instead of the recommendation. */
  reason: string
  /** `chosen`: derate picked it; `yours`: you did, and auto is one click away. */
  source: 'chosen' | 'yours'
  measured: boolean
}

export interface AutoInput {
  runtime: string
  runtimeAuto: boolean
  auto?: AutoChoice[] | null
  /** True while no quant row has been picked by hand. */
  variantAuto: boolean
  variant?: { repo_id: string; label: string } | null
  recommended?: VariantPick | null
  goal: Goal
}

/** The lines "Chosen for you" draws, in the order the pane reads them. */
export function autoNotes(input: AutoInput): AutoNote[] {
  const notes: AutoNote[] = []
  const engine = input.auto?.find((a) => a.field === 'runtime')
  if (input.runtimeAuto && engine) {
    notes.push({ label: 'Engine', value: engine.value, reason: engine.reason, source: 'chosen', measured: engine.evidence === 'measured' })
  } else if (!input.runtimeAuto) {
    notes.push({ label: 'Engine', value: input.runtime, reason: 'You picked this engine.', source: 'yours', measured: false })
  }
  const v = input.variant
  const rec = input.recommended
  if (v && input.variantAuto && rec) {
    const same = v.repo_id === rec.repo_id && v.label === rec.label
    notes.push(
      same
        ? { label: 'Weights', value: rec.label, reason: rec.reason, source: 'chosen', measured: rec.evidence === 'measured' }
        : {
            label: 'Weights',
            value: v.label,
            // `rec.reason` opens with its own label ("awq: best throughput ...").
            reason: `${v.label}: the repository you opened, which fits. For ${input.goal} derate would pick ${rec.reason}`,
            source: 'chosen',
            measured: false,
          },
    )
  } else if (v && !input.variantAuto) {
    notes.push({ label: 'Weights', value: v.label, reason: 'You picked these weights.', source: 'yours', measured: false })
  }
  return notes
}
