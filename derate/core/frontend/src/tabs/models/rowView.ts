// What one row of the Models list says, as data: the muted facts, its speed and
// its memory. Out of `ModelRows.tsx` so `rowView.check.mjs` can hold them, since a
// decision left in a component is one nothing here can check.

import type { MetricsDeploymentFrame } from '../../api/types'
import { sizeLabel } from '../../format'
import { runtimeName } from '../../state/runtime'
import { band, serving, TERMINAL, type ModelRow } from './rows'
import { bandWord, gib, type Word } from './verdictView'

/** The row's one word. A model still loading is not "Running" yet. */
export function rowWord(row: ModelRow): Word {
  const b = band(row)
  if (b !== 'running' || serving(row)) return bandWord(b, row.checking, row.reason != null)
  const stopping = row.deployments.every((d) => TERMINAL.has(d.state) || d.state === 'stopping')
  return { label: stopping ? 'Stopping' : 'Starting', signal: 'warn' }
}

/** The muted line under a name, in order, as plain strings: what it is stored
 *  as, what is serving it, and what a provider would charge. Each fact once --
 *  the curated one-liner used to repeat the size and the quant beside it. */
export function rowFacts(row: ModelRow): string[] {
  const parts: string[] = []
  // ARITHMETIC, not an offer. `capacity._walk` steps down
  // `QUANT_SUGGESTION_ORDER` and answers which scheme WOULD hold -- it never
  // asks whether anybody published the model at that scheme, so "requantized
  // to q2_k" can name a build that does not exist. The real offer is the
  // variant ladder on the model's own page, where every row is a repository
  // that was sized; the model pane's quantization section is it. So this says what it is.
  const quant = row.nativeDtype ?? row.quantHint ?? (row.requantized ? null : row.dtype)
  if (quant) parts.push(quant.toUpperCase())
  if (row.requantized && row.dtype) parts.push(`would fit at ${row.dtype.toUpperCase()}`)
  // One label per RUNNING runtime, distinct -- never one per deployment
  // record. The server keeps terminal deployments deliberately (a FAILED one
  // is still the answer to "what happened to this model"), so a crash-looping
  // model carries hundreds of them: `gpt-oss-20b` reached 200 and printed
  // "vllm" two hundred times into one subtitle. Distinct, and live, because a
  // row with nothing running should say nothing here -- it still bands by its
  // verdict and still says what went wrong. Named rather than counted, the
  // same rule `bandSubtitle` states.
  for (const runtime of [
    ...new Set(
      row.deployments
        .filter((d) => !TERMINAL.has(d.state))
        .map((d) => d.runtime)
        .filter(Boolean),
    ),
  ].sort())
    parts.push(runtimeName(runtime))
  // Who publishes it without serving it, and on what terms. The price is the
  // whole of what switching it on costs, so it belongs on the row rather than
  // only behind a click. Null prices print as "not priced", never as $0 -- the
  // wire keeps "never published a price" and "free" apart on purpose.
  for (const o of row.offers) {
    parts.push(
      o.input_cost_per_mtok != null && o.output_cost_per_mtok != null
        ? `${o.display_name} · $${o.input_cost_per_mtok.toFixed(2)} / $${o.output_cost_per_mtok.toFixed(2)} per Mtok`
        : `${o.display_name} · not priced`,
    )
  }
  // Only for a model that is not here yet, where it helps choose.
  if (row.downloads != null && !row.weightsOn.length && !row.deployments.length)
    parts.push(`${row.downloads.toLocaleString()} downloads`)
  return parts
}

/** Speech comes out as audio and an embedding as one vector, so a tok/s beside
 *  either is a number about nothing. An unknown kind keeps its prediction. */
export function writesText(row: ModelRow): boolean {
  return row.kind !== 'embedding' && row.kind !== 'speech'
}

const tps = (n: number) =>
  n.toLocaleString('en-US', { maximumFractionDigits: n < 10 ? 1 : 0 })

/** Measured when something is being written now, otherwise the fit gate's
 *  prediction, marked as one. Null is no number, never a zero. */
export function speedText(row: ModelRow, frame?: MetricsDeploymentFrame): string | null {
  if (!writesText(row)) return null
  const now = frame?.load?.decode_tps ?? frame?.tokens_per_sec
  if (now) return `${tps(now)} tok/s now`
  return row.predicted_decode_tps == null ? null : `${tps(row.predicted_decode_tps)} tok/s est.`
}

const bare = (bytes: number) => gib(bytes).replace(' GiB', '')

export interface MemoryUse {
  text: string
  title: string
  /** 0..1 of the gate's own budget, 1 when it does not fit. Null draws no bar. */
  share: number | null
  over: boolean
}

/** What it needs against the budget its verdict was taken on, per machine. A
 *  row with no verdict has no such answer and says what it takes on disk. A
 *  running one has none either: its own memory is already out of the budget. */
export function memoryUse(row: ModelRow): MemoryUse | null {
  if (band(row) === 'running') return null
  if (row.verdict && row.needBytes != null && row.headroom != null) {
    const budget = Math.max(0, row.needBytes + row.headroom)
    const over = row.headroom < 0
    return {
      text: over
        ? `${gib(row.needBytes)}, ${bare(budget)} ${row.basis === 'live' ? 'free' : 'at most'}`
        : `${bare(row.needBytes)} of ${gib(budget)}`,
      title:
        `Needs ${gib(row.needBytes)} per machine${row.requantized && row.dtype ? ` at ${row.dtype.toUpperCase()}` : ''}. ` +
        (row.basis === 'live'
          ? `${gib(budget)} can be used right now.`
          : `${gib(budget)} is the most an idle machine can give.`),
      share: over || !budget ? 1 : row.needBytes / budget,
      over,
    }
  }
  if (!row.bytesOnDisk) return null
  // A config with no weights beside it is not 0.0 GiB.
  const size = row.bytesOnDisk < 0.1 * 2 ** 30 ? sizeLabel(row.bytesOnDisk) : gib(row.bytesOnDisk)
  return { text: `${size} on disk`, title: `${size} on disk`, share: null, over: false }
}
