// The Memory safeguards card's decisions, kept out of the component so
// memory.check.mjs can bundle them with platform 'neutral' (no React).
//
// Deliberately no bounds here: the server owns them (settings_store._coerce)
// and answers an out-of-range value with a sentence naming the range, which
// the card shows verbatim. A copy of the range in the client would be a
// second source that drifts the first time one side moves.

import type { Settings, SettingKey, SettingsPatch } from '../../api/types'

export const MEMORY_KEYS = [
  'kv_auto_fp8',
  'kv_reserve_default',
  'kv_measured_headroom',
  'kv_budget_fraction',
] as const satisfies readonly SettingKey[]

export type MemoryKey = (typeof MEMORY_KEYS)[number]

/** What a number field's text asks for. A blank headroom is an instruction
 *  ("the built-in headroom", null); a blank fraction is not, because the
 *  fraction has no null -- it is nothing to send. Text that is not a number
 *  is never sent: the field snaps back rather than PATCHing a NaN. */
export function numberPatch(
  key: 'kv_measured_headroom' | 'kv_budget_fraction',
  text: string,
): SettingsPatch | null {
  const v = text.trim()
  if (v === '') return key === 'kv_measured_headroom' ? { kv_measured_headroom: null } : null
  const n = Number(v)
  if (!Number.isFinite(n)) return null
  return { [key]: n }
}

/** Reset is offered only where there is something in the file to take out.
 *  A value the environment set is the deployment's opinion and is not the
 *  screen's to clear; a default has nothing to reset. */
export function canReset(data: Settings, key: MemoryKey): boolean {
  return data.sources[key] === 'file'
}

export const RESERVE_LABEL: Record<Settings['kv_reserve_default'], string> = {
  worst_case: 'Worst case — every sequence at full context',
  measured: 'Measured peak — what this model has used, plus headroom',
}
