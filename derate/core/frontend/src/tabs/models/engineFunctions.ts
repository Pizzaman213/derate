/** The Functions section's decisions: which rows there are, which can be
 *  picked, and what each one says. What works is the engine's own list
 *  (`/api/runtimes`) and what it costs is the plan's; nothing is typed here. */

import type { EngineFunction, EngineOptions, PlanFunctions, RuntimeInfo } from '../../api/types'
import { withOption } from './launchRequest'
import { gib } from './verdictView'

export interface FunctionRow {
  id: string
  fn: EngineFunction
  label: string
  value: string
  /** It is at its default: the engine's, or derate's pick. */
  off: boolean
  options: { value: string; label: string }[]
  /** Why it cannot be on now; null when it can. */
  blocked: string | null
  why: string
  /** What was measured, one sentence each. */
  facts: string[]
}

const AUTO = ''

/** The engine's own default. Only called for a function with choices. */
const first = (f: EngineFunction): string => f.choices[0]?.value ?? ''

/** The engine's functions somebody picks, in its own order. */
export const picked = (info: RuntimeInfo | null): EngineFunction[] =>
  (info?.functions ?? []).filter((f) => f.state === 'works' && f.choices.length)

/** What derate refuses on this engine, or never offers, each with its reason. */
export const unavailable = (info: RuntimeInfo | null, state: 'refused' | 'not_offered'): EngineFunction[] =>
  (info?.functions ?? []).filter((f) => f.state === state)

/** What it does without being asked, or through a control elsewhere. */
export const builtIn = (info: RuntimeInfo | null): EngineFunction[] =>
  (info?.functions ?? []).filter((f) => f.state === 'works' && !f.choices.length)

/** *plan*, unless it was made for another engine: the last one answered stays
 *  on screen while the next is asked for, and vLLM's says nothing about ds4. */
export const planFor = (info: RuntimeInfo | null, plan: PlanFunctions | null): PlanFunctions | null =>
  plan && plan.engine === info?.name ? plan : null

/** One row per function. *plan* is the last one answered for this model; null
 *  while nothing has answered, and then nothing is said to be unmeasured. */
export function functionRows(
  info: RuntimeInfo | null,
  plan: PlanFunctions | null,
  chosen: Record<string, string>,
  users: number,
): FunctionRow[] {
  const all = picked(info)
  const on = (f: EngineFunction) => {
    const value = chosen[f.id] ?? (f.automatic ? plan?.chosen[f.id] : undefined)
    return value !== undefined && value !== first(f)
  }
  // The plan says it on one of the two; the other is held back only by a
  // choice, since derate's own pick gives way to it.
  const clash = (f: EngineFunction): string | null => {
    for (const other of all) {
      const why = plan?.model[f.id]?.not_with?.[other.id]
      if (why && on(other)) return `${other.label} is on. ${why}`
      const theirs = plan?.model[other.id]?.not_with?.[f.id]
      if (theirs && chosen[other.id] !== undefined && on(other)) return `${other.label} is on. ${theirs}`
    }
    return null
  }
  const blockedBy = (f: EngineFunction): string | null => {
    const facts = plan?.model[f.id]
    if (!plan) return null
    if (facts?.why_not) return facts.why_not
    if (!facts) return 'Nobody has measured it with this file.'
    if (f.one_user && users > 1) return `It works for one user at a time, and Requests at once is ${users}.`
    // Picking this turns on what it needs, unless somebody turned that off.
    const needed = f.needs ? all.find((x) => x.id === f.needs) : undefined
    if (needed && chosen[needed.id] === first(needed)) return `Turn on ${needed.label} first.`
    return clash(f) ?? (needed ? blockedBy(needed) : null)
  }
  return all.map((f) => {
    const facts = plan?.model[f.id]
    const blocked = blockedBy(f)
    const auto = f.automatic ? [{ value: AUTO, label: autoLabel(f, plan) }] : []
    const value = chosen[f.id] ?? (f.automatic ? AUTO : first(f))
    // This file never has it, so the engine's default (a cache size) is not true of it.
    const never = facts?.why_not && (value === AUTO || value === first(f))
    const known = never ? [{ value, label: 'Not used' }] : [...auto, ...f.choices]
    return {
      id: f.id,
      fn: f,
      label: f.label,
      value,
      off: value === AUTO || value === first(f),
      // A saved setup's value this engine has no name for is shown, not hidden.
      options: known.some((o) => o.value === value) ? known : [...known, { value, label: value }],
      blocked,
      why: f.why,
      facts: blocked && !on(f) ? [] : measured(f, facts, value === AUTO ? (plan?.chosen[f.id] ?? first(f)) : value),
    }
  })
}

function autoLabel(f: EngineFunction, plan: PlanFunctions | null): string {
  if (!plan) return 'Auto'
  const value = plan.chosen[f.id] ?? first(f)
  return `Auto (${(f.choices.find((c) => c.value === value)?.label ?? value).toLowerCase()})`
}

function measured(f: EngineFunction, facts: PlanFunctions['model'][string] | undefined, value: string): string[] {
  if (!facts) return []
  // At the default it costs nothing, so what a choice would cost names it.
  const off = value === first(f)
  const most = f.choices.reduce((a, b) => ((facts.extra_bytes?.[b.value] ?? 0) > (facts.extra_bytes?.[a.value] ?? 0) ? b : a))
  const extra = facts.extra_bytes?.[off ? most.value : value] ?? 0
  // The last choice is the one launched; the others take no more than it did.
  const said = `${f.choices[0]?.label} → ${f.choices.at(-1)?.label}`.replace(/\bO(ff|n)\b/g, 'o$1')
  return [
    // A tenth either way is two runs of the same launch. One there for speed
    // says it all the same: no faster is what somebody has to know.
    facts.speeds?.length && (f.automatic || facts.speeds.some((s) => Math.abs(s.on / s.off - 1) > 0.1))
      ? `Measured, ${said}: ${facts.speeds.map((s) => `${s.asked} ${Math.round(s.off)} → ${Math.round(s.on)}`).join(', ')} tok/s.`
      : '',
    // No function reads faster; one that seems to was launched on a warmer disk.
    facts.reads && facts.reads.on < 0.9 * facts.reads.off
      ? `Reading a long prompt, ${said}: ${facts.reads.off} → ${facts.reads.on} tok/s, so replies start later.`
      : '',
    extra > 0 ? `${off ? `${most.label} takes` : 'Takes'} ${gib(extra)} more memory.` : '',
    facts.file_bytes
      ? `${off ? `${f.choices.at(-1)?.label} downloads` : 'Downloads'} ${gib(facts.file_bytes)} from ${facts.file_repo} the first time.`
      : '',
  ].filter(Boolean)
}

/** The session's options with one function set. Its default is not sent, but
 *  for an automatic one, where unsent means "derate picks". */
export function setFunction(options: EngineOptions, f: EngineFunction, value: string): EngineOptions {
  const next = { ...options.functions }
  if (value === (f.automatic ? AUTO : first(f))) delete next[f.id]
  else next[f.id] = value
  return withOption(options, { functions: next })
}

/** The section's heading: everything that is on. */
export function functionsSummary(rows: FunctionRow[], plan: PlanFunctions | null): string {
  const on = rows
    .map((r) => {
      const value = r.value === AUTO ? plan?.chosen[r.id] : r.value
      if (value === undefined || value === first(r.fn)) return ''
      const label = r.options.find((o) => o.value === value)?.label ?? value
      return value === 'on' ? r.label.toLowerCase() : `${r.label.toLowerCase()} ${label}`
    })
    .filter(Boolean)
  return `Functions — ${on.length ? on.join(', ') : 'all at their defaults'}`
}

/** Which of vLLM's own controls this engine takes. Everything is shown until
 *  the list has loaded, and by the caller while a value is set, so that a
 *  refused one can be cleared. */
export function takes(info: RuntimeInfo | null) {
  const option = (name: string) => !info || info.engine_options.includes(name)
  return {
    speculative: !info || info.supports.speculative || info.supports.speculative_some === true,
    scheduler: option('max_num_batched_tokens'),
    graphs: !info || info.supports.graph_capture,
    kvWidth: !info || info.kv_dtypes.length > 0,
    prefix: option('prefix_caching'),
    quantization: !info || info.supports.quantization,
    yarn: option('rope_factor'),
    multimodal: option('limit_mm_per_prompt'),
    sampling: option('generation_overrides'),
    ownFlags: info?.supports.own_flags !== false,
    // Hidden, not shown, while the list loads: few engines take it.
    offload: info?.engine_options.includes('cpu_offload_gb') === true,
  }
}
