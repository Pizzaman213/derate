// What the bar offers while somebody types: the searches they used before, the
// rest of a half-typed filter, filters a plain word might mean, and models.
// Data only, like `query.ts`, so `query.check.mjs` can drive it.

import { holdsKey } from '../../api/keyshape'
import { KEY_PATTERN } from '../../api/redact'
import { KINDS } from './kinds'
import {
  asBar,
  describeQuery,
  ENGINES,
  linkIn,
  modelCount,
  parseQuery,
  passes,
  quantValues,
  sameFilter,
  valueKey,
  type FilterContext,
  type HfLink,
  type ParsedQuery,
  type QueryFilter,
} from './query'
import { hitRanges, machines, matches, nameMatches, runners, type ModelRow } from './rows'
import { rowWord } from './rowView'
import { runtimeName } from '../../state/runtime'
import { gib, type Word } from './verdictView'

export interface Suggestion {
  /** `offer` is a filter the words might mean, so nothing but picking it takes it. */
  kind: 'filter' | 'offer' | 'model' | 'link' | 'recent'
  text: string
  note: string
  hits: [number, number][]
  /** A model suggestion's verdict, for its lamp. */
  word?: Word
  action: { type: 'query'; query: string } | { type: 'open'; modelId: string; quant: string | null }
}

export interface SuggestionSection {
  title: string
  items: Suggestion[]
}

/** A node as the `on:` completion describes it. */
export interface SuggestNode {
  id: string
  freeBytes: number | null
  running: number
}

const KEYWORDS: { word: string; note: string }[] = [
  { word: 'fits', note: 'fits right now' },
  { word: 'pinned', note: 'pinned by an admin' },
  { word: 'on:', note: 'runs or is cached on a node' },
  { word: 'quant:', note: 'has a quant' },
  { word: 'task:', note: 'kind of model' },
  { word: 'engine:', note: 'running on an engine' },
]

/** Everything `suggest` reads besides the text. */
export interface SuggestContext extends FilterContext {
  nodes: SuggestNode[]
  rows: ModelRow[]
  recent?: string[]
  /** How many models the list would show for a whole query. Null when only the
   *  hub can say. */
  count(query: string): number | null
}

/** Filters a plain word could mean: "vision" is a kind, "bf16" a quant, a
 *  machine's name that machine. Offered and never applied, because the same
 *  word may be the model's name; taking one swaps the word for the filter. */
function filterOffers(text: string, ctx: SuggestContext): Suggestion[] {
  const pool: { token: string; label: string; says: string[] }[] = [
    ...KINDS.map((k) => ({
      token: `task:${k.id}`,
      label: `${k.label} models`,
      says: [k.id, ...k.label.toLowerCase().split(' '), ...k.words],
    })),
    ...ctx.nodes.map((n) => ({
      token: `on:${n.id}`,
      label: `On ${n.id}`,
      says: [n.id.toLowerCase(), ...n.id.toLowerCase().split('-')],
    })),
    ...ENGINES.map((e) => ({ token: `engine:${e}`, label: `Running on ${runtimeName(e)}`, says: [e] })),
    ...quantValues(ctx.rows).map((q) => ({ token: `quant:${q}`, label: `${q.toUpperCase()} weights`, says: [q] })),
  ]
  const parts = text.split(/\s+/).filter(Boolean)
  const on = parseQuery(text).filters
  const offered = new Set<string>()
  const out: Suggestion[] = []
  parts.forEach((part, i) => {
    const word = part.toLowerCase()
    if (parseQuery(part).filterTokens.length) return
    for (const p of pool) {
      // Two letters name a quant (q4) and nothing else: "to" is in two labels.
      if (word.length < (p.token.startsWith('quant:') ? 2 : 3)) continue
      if (!p.says.some((s) => s.startsWith(word))) continue
      const means = parseQuery(p.token).filters
      if (offered.has(p.token) || on.some((f) => sameFilter(f, means[0]!))) continue
      const query = [...parts.slice(0, i), p.token, ...parts.slice(i + 1)].join(' ') + ' '
      const n = ctx.count(query)
      // Nothing to count until the hub answers the words that are left, so this
      // says only that there is something of the kind.
      if (n === 0 || (n == null && !ctx.rows.some((r) => passes(r, means, ctx)))) continue
      offered.add(p.token)
      out.push({
        kind: 'offer',
        text: p.label,
        note: n == null ? '' : modelCount(n),
        hits: [],
        action: { type: 'query', query },
      })
    }
  })
  return out.slice(0, 4)
}

/** Searches worth offering again, newest first. */
export const RECENTS = 5

/** Whether a search may leave the box: for the address, the recent searches or
 *  the hub. A key pasted here by mistake must not. */
export function mayKeep(text: string): boolean {
  return !holdsKey(text) && text.replace(KEY_PATTERN, '') === text
}

export function withRecent(recent: string[], query: string): string[] {
  const q = query.trim().replace(/\s+/g, ' ')
  if (!q || linkIn(q)) return recent
  return [q, ...recent.filter((r) => r.toLowerCase() !== q.toLowerCase())].slice(0, RECENTS)
}

/** What finishes a half-typed filter, and what is worth saying beside each. */
function valuesFor(key: QueryFilter['key'], head: string, ctx: SuggestContext): { value: string; note: string }[] {
  switch (key) {
    case 'on':
      return ctx.nodes.map((n) => ({
        value: n.id,
        note: `${gib(n.freeBytes)} free · ${n.running} running`,
      }))
    case 'quant':
      return quantValues(ctx.rows).map((q) => {
        const n = ctx.count(`${head}quant:${q} `)
        return { value: q, note: n == null ? '' : modelCount(n) }
      })
    case 'engine':
      return ENGINES.map((v) => ({ value: v, note: runtimeName(v) }))
    default:
      return KINDS.map((k) => ({ value: k.id, note: k.label }))
  }
}

function filterValues(last: string, head: string, ctx: SuggestContext): Suggestion[] {
  const kv = valueKey(last)
  if (!kv) return []
  const prefix = kv.value.toLowerCase()
  return valuesFor(kv.key, head, ctx)
    .filter((c) => c.value.toLowerCase().startsWith(prefix) && c.value.toLowerCase() !== prefix)
    .slice(0, 6)
    .map((c) => ({
      kind: 'filter',
      text: `${kv.key}:${c.value}`,
      note: c.note,
      hits: [],
      action: { type: 'query', query: `${head}${kv.key}:${c.value} ` },
    }))
}

function filterWords(last: string, head: string): Suggestion[] {
  if (last.length < 2) return []
  const low = last.toLowerCase()
  return KEYWORDS.filter((k) => k.word.startsWith(low) && k.word !== low).map((k) => ({
    kind: 'filter',
    text: k.word,
    note: k.note,
    hits: [],
    action: { type: 'query', query: head + k.word + (k.word.endsWith(':') ? '' : ' ') },
  }))
}

function fromLink(link: HfLink, ctx: SuggestContext): Suggestion {
  return {
    kind: 'link',
    text: link.repo + (link.quant ? ' · ' + link.quant : ''),
    note: ctx.rows.some((r) => r.model_id === link.repo)
      ? 'already known to this cluster'
      : `Added ${link.repo} from the link. derate reads its config next, then checks the fit.`,
    hits: [],
    action: { type: 'open', modelId: link.repo, quant: link.quant },
  }
}

function modelsMatching(q: ParsedQuery, ctx: SuggestContext): Suggestion[] {
  if (!q.words) return []
  // What is called that first, then what is already here.
  const rank = (r: ModelRow) => (nameMatches(r, q.words) ? 0 : 2) + (machines(r).length ? 0 : 1)
  return ctx.rows
    .filter((r) => matches(r, q.words) && passes(r, q.filters, ctx))
    .sort((a, b) => rank(a) - rank(b))
    .slice(0, 6)
    .map((r) => {
      const word = rowWord(r)
      const nodes = [...new Set(runners(r.deployments).flatMap((d) => d.node_ids))].join(', ')
      return {
        kind: 'model',
        text: r.model_id,
        note: word.label + (nodes ? ' · ' + nodes : ''),
        hits: hitRanges(r.model_id, q.words),
        word,
        action: { type: 'open', modelId: r.model_id, quant: null },
      }
    })
}

export function suggest(text: string, ctx: SuggestContext): SuggestionSection[] {
  const filled = (sections: SuggestionSection[]) => sections.filter((s) => s.items.length)
  if (!text.trim())
    return filled([
      {
        title: 'Recent searches',
        items: (ctx.recent ?? []).map((q) => ({
          kind: 'recent',
          text: describeQuery(q),
          note: '',
          hits: [],
          action: { type: 'query', query: asBar(q) },
        })),
      },
    ])
  const link = linkIn(text)
  if (link) return [{ title: 'From this link', items: [fromLink(link, ctx)] }]

  const last = /\s$/.test(text) ? '' : (text.split(/\s+/).pop() ?? '')
  const head = text.slice(0, text.length - last.length)
  const q = parseQuery(text)
  return filled([
    { title: 'Finish the filter', items: filterValues(last, head, ctx) },
    { title: 'Filters', items: filterWords(last, head) },
    { title: 'Show only', items: filterOffers(text, ctx) },
    { title: `Models matching “${q.words}”`, items: modelsMatching(q, ctx) },
  ])
}
