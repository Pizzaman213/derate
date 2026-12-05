// The wire shapes of what derate chooses on the operator's behalf
// (`backend/models/autotune/`). Their own file because `types.ts` is at its
// line budget; `tabs/models/autoChoice.ts` is what reads them.

/** What "Optimise for" asks the automatic choices to favour. */
export type Goal = 'quality' | 'throughput' | 'latency'

/** One server-side choice (`autotune.choice.Choice.as_dict`). */
export interface AutoChoice {
  field: string
  value: string
  reason: string
  evidence: 'measured' | 'rule'
  passed_over: { value: string; reason: string }[]
}

/** The ladder's recommendation (`/api/models/variants` `recommended`). */
export interface VariantPick {
  repo_id: string
  label: string
  dtype: string
  reason: string
  /** The goal it was chosen for; absent from a gateway that predates goals. */
  goal?: Goal
  evidence?: 'measured' | 'rule'
}
