// Selection over the quant ladder the gateway already judged. No fit
// arithmetic here: every verdict, size and rank is the server's, and these
// functions only choose among rows and group them for the picker.

import type { QuantVariant, VariantLadder } from '../../api/types'
import type { Runtime } from '../../state/runtime'
import { loadsOnlyGguf, servesOnCluster } from '../../state/runtime'
import { partitionForRuntime, variantKey } from './ollamaTarget'

export type Tier = '16' | '8' | '6' | '5' | '4' | '3' | '2' | '1' | 'other'

export const TIER_ORDER: Tier[] = ['16', '8', '6', '5', '4', '3', '2', '1', 'other']

const BIT_STEPS: [number, Tier][] = [
  [12, '16'],
  [7.5, '8'],
  [5.5, '6'],
  [4.75, '5'],
  [3.5, '4'],
  [2.75, '3'],
  [1.9, '2'],
]

/** A llama.cpp quant name's own level: `Q4_K_M`, `UD-Q4_K_XL`, `IQ4_XS`, `Q8_0`. */
const QUANT_NAME = /(?:^|[-_.])I?Q(\d)(?:_|$)/

/** Precision tab for a row.
 *
 *  A llama.cpp quant name wins when there is one: it is the precision class
 *  the publisher chose and the one people search for, and K-quants carry block
 *  overhead (Q4_K_M measures ~4.9 bpw) that would otherwise file every "Q4"
 *  under 5-bit. Measured bits decide everything else -- AWQ, NVFP4, FP8 and
 *  bf16 repositories, whose names say nothing reliable -- and the label rules
 *  are the last resort for a row with neither. */
export function tierOf(v: QuantVariant): Tier {
  const l = v.label.toUpperCase()
  const named = QUANT_NAME.exec(l)?.[1]
  if (named && (TIER_ORDER as string[]).includes(named)) return named as Tier
  if (v.bits_per_weight != null) {
    for (const [min, tier] of BIT_STEPS) if (v.bits_per_weight >= min) return tier
    return '1'
  }
  if (/BF16|F16|FP16/.test(l)) return '16'
  if (/FP8|Q8/.test(l)) return '8'
  if (/NVFP4|MXFP4|AWQ|GPTQ|BNB|INT4/.test(l)) return '4'
  const d = /Q(\d)/.exec(l)?.[1]
  return d && (TIER_ORDER as string[]).includes(d) ? (d as Tier) : 'other'
}

export function formatOf(v: QuantVariant): 'gguf' | 'safetensors' {
  return v.gguf_file != null ? 'gguf' : 'safetensors'
}

export function isUnslothDynamic(v: QuantVariant): boolean {
  return v.label.toUpperCase().startsWith('UD-')
}

export interface Pick {
  title: string
  why: string
  variant: QuantVariant
}

function isRecommended(ladder: VariantLadder, v: QuantVariant): boolean {
  const r = ladder.recommended
  return r != null && r.repo_id === v.repo_id && r.label === v.label
}

const ROOMY: ReadonlySet<Tier> = new Set<Tier>(['16', '8', '6', '5', '4'])

/** The servable rows this runtime may RECOMMEND or open on. A GGUF on a
 *  runtime that also loads safetensors (vllm with vllm-gguf-plugin) is
 *  offered -- selectable in the list, launchable from a pasted link -- but
 *  never picked for the operator: it serves on one rank only, through a
 *  plugin, and as the smallest file that fits it would win every ranking.
 *  llamacpp, ds4 and ollama load GGUF and nothing else, so nothing is held back
 *  there; nor anywhere the repository offers this runtime nothing else. */
function recommendable(servable: QuantVariant[], runtime: Runtime): QuantVariant[] {
  if (!servesOnCluster(runtime) || loadsOnlyGguf(runtime)) return servable
  const rest = servable.filter((v) => !v.gguf_file)
  return rest.length ? rest : servable
}

/** The Recommended tab's cards, in the gateway's rank order. */
export function recommendedPicks(ladder: VariantLadder, runtime: Runtime): Pick[] {
  const servable = recommendable(partitionForRuntime(ladder.variants, runtime, ladder.gguf_runtimes).servable, runtime)
  const picks: Pick[] = []

  // The gateway's recommendation is runtime-blind (it can name a GGUF while
  // vllm is picked), so it only leads when this runtime can serve it; failing
  // that, rank order is fit first then quality, so the first servable row that
  // fits is the same claim made for this runtime.
  const best = servable.find((v) => isRecommended(ladder, v)) ?? servable.find((v) => v.fits === true)
  const idle = servable.find((v) => v.static_fits === true)
  if (best)
    picks.push({ title: 'BEST QUALITY THAT FITS', why: 'Highest precision your nodes can hold right now.', variant: best })
  else if (idle)
    picks.push({ title: 'BEST ONCE A NODE IS FREE', why: 'Highest precision that fits on idle hardware.', variant: idle })
  else if (servable[0])
    picks.push({ title: 'CLOSEST AVAILABLE', why: 'Nothing here fits; this is the nearest option.', variant: servable[0] })

  const ud = servable.find(
    (v) => isUnslothDynamic(v) && v.label.toUpperCase() === 'UD-Q4_K_XL' && v.static_fits !== false,
  )
  if (ud)
    picks.push({
      title: 'UNSLOTH’S PICK',
      why: 'Unsloth Dynamic 4-bit: the layers that matter more keep more bits.',
      variant: ud,
    })

  let roomy: QuantVariant | null = null
  for (const v of servable) {
    if (v.fits !== true || v.file_bytes == null || !ROOMY.has(tierOf(v))) continue
    if (roomy == null || v.file_bytes < (roomy.file_bytes as number)) roomy = v
  }
  if (roomy)
    picks.push({
      title: 'MOST ROOM FOR CONTEXT',
      why: 'Smallest file at 4-bit or above, leaving the most memory for the KV cache.',
      variant: roomy,
    })

  const seen = new Set<string>()
  return picks.filter((p) => {
    const k = variantKey(p.variant)
    if (seen.has(k)) return false
    seen.add(k)
    return true
  })
}

/** The row selected before the operator picks one. `preferLabel` comes from a
 *  pasted `repo:QUANT` link, which usually omits Unsloth's `UD-` prefix. */
export function defaultVariant(
  ladder: VariantLadder | null,
  runtime: Runtime,
  preferLabel: string | null,
): QuantVariant | null {
  if (!ladder) return null
  const { servable, reference } = partitionForRuntime(ladder.variants, runtime, ladder.gguf_runtimes)
  if (preferLabel) {
    const want = preferLabel.toUpperCase()
    const named = [...servable, ...reference].filter((v) => {
      const l = v.label.toUpperCase()
      return l === want || l.replace(/^UD-/, '') === want
    })
    // Several publishers ship a `Q8_0`: the linked repository's own wins.
    const hit = named.find((v) => v.repo_id === ladder.model_id) ?? named[0]
    if (hit) return hit
  }
  // A page whose id names one file (a hub blob) is about that file: it opens
  // on it, even where another publisher's larger copy ranks first. The page of
  // a GGUF vLLM was serving judged softmaxxer101's instead (3090 bed).
  const ownFile = servable.find((v) => v.source === 'self' && v.gguf_file)
  if (ownFile) return ownFile
  return (
    // The recommendation only when this runtime can serve it: it is
    // runtime-blind, and a default that opens on a refusal is a dead end.
    // A GGUF under vllm only when the repository offers it nothing else.
    recommendable(servable, runtime).find((v) => isRecommended(ladder, v)) ??
    // Nothing recommended (an unsized ladder) is no reason to open on
    // somebody else's repository: the page's own checkpoint comes first.
    // RadixArk/Qwen4-35B-A3B-NVFP4 opened on Qwen/Qwen4-35B-A3B-FP8, rank 4
    // against its own 21, and the card judged a model nobody had asked about.
    recommendable(servable, runtime).find((v) => v.source === 'self') ??
    recommendable(servable, runtime)[0] ??
    ladder.variants[0] ??
    null
  )
}

/** What to offer when *refused* cannot run on this runtime: a row of the same
 *  model that it loads, one that fits before one nobody has judged (an unsized
 *  ladder says null for every Qwen4 row), never one that does not fit. It is
 *  the version to judge next, not a promise: picking it plans it. */
export function runnableInstead(ladder: VariantLadder | null, runtime: Runtime, refused: QuantVariant): QuantVariant | null {
  if (!ladder || !servesOnCluster(runtime)) return null
  const all = partitionForRuntime(ladder.variants, runtime, ladder.gguf_runtimes).servable.filter(
    (v) => v.fits !== false && v.file_bytes && variantKey(v) !== variantKey(refused) && (loadsOnlyGguf(runtime) || !v.gguf_file),
  )
  const fitting = all.filter((v) => v.fits === true)
  const rows = fitting.length ? fitting : all
  return rows.find((v) => isRecommended(ladder, v)) ?? rows.find((v) => v.source === 'self') ?? rows[0] ?? null
}

export interface RepoGroup {
  repo: string
  variants: QuantVariant[]
  minBytes: number | null
  maxBytes: number | null
  pick: QuantVariant
}

/** The ladder by repository, base model first, each with the row a `Use`
 *  button should select. */
export function repoGroups(ladder: VariantLadder, runtime: Runtime): RepoGroup[] {
  const servable = new Set(partitionForRuntime(ladder.variants, runtime, ladder.gguf_runtimes).servable)
  const byRepo = new Map<string, QuantVariant[]>()
  for (const v of ladder.variants) {
    const list = byRepo.get(v.repo_id)
    if (list) list.push(v)
    else byRepo.set(v.repo_id, [v])
  }
  const groups = [...byRepo.entries()].map(([repo, variants]): RepoGroup => {
    const sizes = variants.map((v) => v.file_bytes).filter((b): b is number => b != null)
    return {
      repo,
      variants,
      minBytes: sizes.length ? Math.min(...sizes) : null,
      maxBytes: sizes.length ? Math.max(...sizes) : null,
      pick:
        variants.find((v) => servable.has(v) && v.fits === true) ??
        variants.find((v) => v.static_fits === true) ??
        (variants[0] as QuantVariant),
    }
  })
  const base = groups.findIndex((g) => g.repo === ladder.model_id)
  if (base > 0) groups.unshift(...groups.splice(base, 1))
  return groups
}
