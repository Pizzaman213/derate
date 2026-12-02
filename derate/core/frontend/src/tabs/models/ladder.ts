/** The variant table's pure derivations, out here so they can be checked.
 *
 *  `QuantSection.tsx` is a component module: `rows.check.mjs` and
 *  `quantPicks.check.mjs` bundle plain TS and cannot reach into it. These
 *  functions are where the table decides what a verdict LOOKS like, which is
 *  exactly the judgement that wants a verifier -- the wire is asserted
 *  elsewhere, and a green `tsc` says nothing about any of them.
 */
import type { LadderBasis, QuantVariant } from '../../api/types'
import { gbytes } from '../../format'

export interface Lamp {
  signal: 'live' | 'warn' | 'fault' | 'idle'
  label: string
}

/** The Fit column's lamp.
 *
 *  Every verdict field on a row is the fit gate's answer about the machines in
 *  `sized_on`: `_variant_verdicts` filters to profiles with addressable memory
 *  before it walks, so a provider's box is not merely unaccounted for, it was
 *  excluded. Under a runtime that serves from that box the lamp would be
 *  reporting a different machine -- so it reports nothing, which is what the
 *  hollow state is for.
 */
export function fitLamp(variant: QuantVariant, onCluster = true): Lamp {
  if (!onCluster) return { signal: 'idle', label: 'not judged here' }
  switch (variant.verdict) {
    case 'fits':
      return { signal: 'live', label: 'fits' }
    case 'fits_degraded':
      return { signal: 'warn', label: 'loads, but decode is slow' }
    case 'wont_fit':
      // Two different situations drew identically here. The gate refuses
      // either way -- the signal stays `fault`, the live verdict governs, and
      // the Serve button stays shut -- but a row the hardware HOLDS, blocked
      // only by what is resident this second, wants somebody to go and look at
      // the machine rather than give up on the model.
      return variant.static_fits === true
        ? { signal: 'fault', label: 'will not fit right now — fits on an idle machine' }
        : { signal: 'fault', label: 'will not fit' }
    default:
      // A launchable row with no measured size was never handed to the gate,
      // and "not checked" is the wrong word for that: it reads as a spinner
      // that has not landed yet, when the truth is that nothing is coming.
      // The gateway refuses to judge these rather than pricing them from the
      // dtype formula -- on `Qwen/Qwen3.8-Flash-Next` that formula claimed
      // 54.7 GiB to spare on a checkpoint that overflows by 4.1.
      return unsized(variant)
        ? { signal: 'idle', label: 'cannot be sized' }
        : { signal: 'idle', label: 'not checked' }
  }
}

/** A row the fit gate deliberately did not judge.
 *
 *  Mirrors `capacity_api.py::_unsized`. A GGUF row is never launchable and is
 *  priced from its own measured files, so this is only ever true of a
 *  safetensors repository whose weight index could not be read -- gated,
 *  rate-limited, or publishing no index at all.
 */
export function unsized(variant: QuantVariant): boolean {
  return variant.launchable && variant.file_bytes == null
}

/** The Decode cell.
 *
 *  The gateway sends `predicted_decode_tps` on every row it judged, refusals
 *  included -- it is a real property of the shape and the bandwidth, and the
 *  wire does not decide what a table prints. The screen does, and a throughput
 *  is about a model that loaded: printed under a refusal it reads as a promise
 *  about something that is not going to run.
 *
 *  Gated on `fits`, not on `verdict === 'fits'`, and the difference is the
 *  point: `fits` is true for `fits_degraded` too, so the one row whose whole
 *  reason for existing IS its decode figure keeps it.
 */
export function decodeLabel(variant: QuantVariant): string {
  return variant.predicted_decode_tps != null && variant.fits === true
    ? `${variant.predicted_decode_tps.toFixed(0)} tok/s`
    : '—'
}

/** Degrees above one, in the planner's own abbreviations: "TP 2 · PP 2". The
 *  Verdict card and the captions spell a split through this, so one plan reads
 *  one way on the page. */
export function degreeText(p: {
  tensor_parallel: number
  pipeline_parallel?: number
  expert_parallel?: number
  data_parallel?: number
}): string {
  return [
    p.tensor_parallel > 1 ? `TP ${p.tensor_parallel}` : null,
    (p.pipeline_parallel ?? 1) > 1 ? `PP ${p.pipeline_parallel}` : null,
    (p.expert_parallel ?? 1) > 1 ? `EP ${p.expert_parallel}` : null,
    (p.data_parallel ?? 1) > 1 ? `DP ${p.data_parallel}` : null,
  ]
    .filter(Boolean)
    .join(' · ')
}

/** Machines named, never counted, with the split when above 1: two machines
 *  sharded, two in a pipeline and two considered separately are different
 *  answers over the same list. Shared by both captions on the Models tab (`machinesPhrase` and
 *  `sizedOnCaption`), so they cannot drift into two phrasings. */
export function namedPlacement(
  nodes: string[],
  split: { tensor_parallel: number; pipeline_parallel?: number },
  empty: string,
): string {
  if (nodes.length === 0 || !nodes[0]) return empty
  if (nodes.length === 1) return nodes[0]
  const listed = `${nodes.slice(0, -1).join(', ')} and ${nodes[nodes.length - 1]}`
  const degrees = degreeText(split)
  return degrees ? `${listed} (${degrees})` : listed
}

/** What a set of verdicts was judged against, as a clause. One wording for
 *  the model list's caption and the quantization ladder's, which state the
 *  same four facts from two payloads. `perNode` is the binding figure, left
 *  out rather than drawn as 0 when there is none. */
export function budgetClause(b: {
  hostMemory: boolean
  localServing: boolean
  live: boolean
  oneNode: boolean
  perNode?: number | null
}): string {
  const figure = b.perNode == null ? '' : ` (${gbytes(b.perNode)} GiB per node)`
  if (b.hostMemory) {
    return b.localServing
      ? 'against host memory — no GPU was found, so these are sized for the CPU runtime'
      : 'against host memory — no GPU was found, so nothing here can be served from it'
  }
  if (!b.live) return `against the idle-hardware ceiling${figure} — there is no live memory reading`
  return `against what ${b.oneNode ? 'that node' : 'the nodes'} can hand out right now${figure}`
}

/** The sentence under the Quantization header: which machines, at what
 *  degree and on which budget every row below was judged.
 *
 *  It existed until the Models tab redesign dropped it, and without it the
 *  ladder's default -- the planner's group of like machines, split its way
 *  across all of them -- was invisible. Ticking the same two Sparks the rows
 *  were already sized on then changed nothing, and that read as the board
 *  being ignored. The figure is the binding (smallest) one across the
 *  placement, which is what the fit gate gates on. */
export function sizedOnCaption(basis: LadderBasis): string {
  const nodes = basis.nodes ?? []
  // Absent is not live: a caption that assumes a reading claims one nobody took.
  const live = basis.budget_is_live === true
  const clause = budgetClause({
    hostMemory: basis.budget_basis === 'host_memory',
    localServing: basis.local_serving !== false,
    live,
    oneNode: nodes.length === 1,
    perNode: live ? basis.allocatable_per_node : basis.usable_per_node,
  })
  return `Sized on ${namedPlacement(nodes, basis, 'this cluster')}, ${clause}.`
}
