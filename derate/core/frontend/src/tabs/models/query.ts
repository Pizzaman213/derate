// The search box's grammar: plain words, typed filters, and a pasted
// Hugging Face link; the bar's chips; and the Filters menu. Pure, so `query.check.mjs` can drive it without a browser.

import { KINDS } from './kinds'
import { fitsNow, formats, machines, TERMINAL, type ModelRow } from './rows'
import { RUNTIME_OPTIONS, runtimeName, servesOnCluster } from '../../state/runtime'

export interface HfLink {
  repo: string
  quant: string | null
}

// Whole-text match: a link is the only thing in the box or it is not a link.
// `:QUANT` sits directly after the repo (the `hf.co/<repo>:Q4_K_M` form
// llama.cpp and Ollama accept); anything after a `/`, `?` or `#` is a page
// inside the repo and names the same model.
const HF_LINK =
  /^(?:https?:\/\/)?(?:www\.)?(?:huggingface\.co|hf\.co)\/([A-Za-z0-9][A-Za-z0-9._-]*)\/([A-Za-z0-9][A-Za-z0-9._-]*)(?::([A-Za-z0-9._-]+))?(?:[/?#].*)?$/i

// Hub sections that look like an owner and are not one.
const NOT_OWNERS = new Set(['models', 'datasets', 'spaces'])

// A file link: `/resolve/<rev>/<file>.gguf` or `/blob/<rev>/<file>.gguf`.
const FILE_PATH = /^\/(?:resolve|blob)\/[^/]+\/(?:.*\/)?([^/?#]+\.gguf)(?:[?#].*)?$/i
// The quant token at the end of a GGUF filename.
const GGUF_QUANT = /(?:^|[-_.])((?:UD-)?(?:I?Q\d[A-Z0-9_]*|BF16|F16|FP8))\.gguf$/i

export function parseHfLink(text: string): HfLink | null {
  const t = text.trim()
  const m = HF_LINK.exec(t)
  const owner = m?.[1]
  const repo = m?.[2]
  if (!owner || !repo) return null
  if (NOT_OWNERS.has(owner.toLowerCase())) return null
  let quant = m?.[3] ? m[3].toUpperCase() : null
  if (!quant) {
    const rest = t.slice(t.toLowerCase().indexOf(`${owner}/${repo}`.toLowerCase()) + owner.length + 1 + repo.length)
    const file = FILE_PATH.exec(rest)?.[1]
    const q = file ? GGUF_QUANT.exec(file)?.[1] : undefined
    if (q) quant = q.toUpperCase()
  }
  return { repo: `${owner}/${repo}`, quant }
}

export type QueryFilter =
  | { key: 'fits' | 'pinned' }
  | { key: 'on' | 'quant' | 'task' | 'engine'; value: string }

/** What a filter needs beyond the row. */
export interface FilterContext {
  /** The server's pin list. */
  pins?: ReadonlySet<string>
  /** `wholeNames`. */
  whole?: ReadonlySet<string>
}

/** Every node and format there is, as the token that names it. A typed value
 *  matches part of a name, so `on:26af` works; a value that IS a name means
 *  that one, or `on:spark-1` took in spark-10. */
export function wholeNames(rows: ModelRow[], nodes: string[]): ReadonlySet<string> {
  const on = new Set([...nodes, ...rows.flatMap(machines)].map((n) => `on:${n.toLowerCase()}`))
  return new Set([...on, ...rows.flatMap(formats).map((q) => `quant:${q}`)])
}

export interface ParsedQuery {
  words: string
  filters: QueryFilter[]
  /** The tokens that became filters, as typed, for the chips. */
  filterTokens: string[]
  link: HfLink | null
}

const VALUE_KEYS = ['on', 'quant', 'task', 'engine'] as const
type ValueKey = (typeof VALUE_KEYS)[number]

export function valueKey(token: string): { key: ValueKey; value: string } | null {
  const i = token.indexOf(':')
  if (i < 0) return null
  const key = token.slice(0, i).toLowerCase()
  if (!(VALUE_KEYS as readonly string[]).includes(key)) return null
  return { key: key as ValueKey, value: token.slice(i + 1) }
}

/** The pasted link in the box, if there is one. Looked for word by word, so a
 *  link still opens with a filter already in the bar. */
export const linkIn = (text: string) =>
  text.split(/\s+/).reduce<HfLink | null>((found, word) => found ?? parseHfLink(word), null)

export function parseQuery(text: string): ParsedQuery {
  const link = linkIn(text)
  if (link) return { words: '', filters: [], filterTokens: [], link }
  const words: string[] = []
  const filters: QueryFilter[] = []
  const filterTokens: string[] = []
  for (const token of text.split(/\s+/)) {
    if (!token) continue
    const low = token.toLowerCase()
    if (low === 'fits' || low === 'fits:') {
      filters.push({ key: 'fits' })
      filterTokens.push(token)
      continue
    }
    if (low === 'pinned' || low === 'pinned:') {
      filters.push({ key: 'pinned' })
      filterTokens.push(token)
      continue
    }
    const kv = valueKey(token)
    if (kv) {
      // A half-typed `on:` filters nothing yet; searching for the literal
      // text would empty the list while the operator is still typing.
      if (!kv.value) continue
      filters.push({ key: kv.key, value: kv.value.toLowerCase() })
      filterTokens.push(token)
      continue
    }
    words.push(low)
  }
  return { words: words.join(' '), filters, filterTokens, link: null }
}

export function rowPasses(row: ModelRow, f: QueryFilter, fctx: FilterContext = {}): boolean {
  const named = (name: string, value: string) =>
    fctx.whole?.has(`${f.key}:${value}`) ? name === value : name.includes(value)
  switch (f.key) {
    case 'fits':
      return fitsNow(row)
    case 'pinned':
      return fctx.pins?.has(row.model_id) === true
    case 'on':
      return machines(row).some((n) => named(n.toLowerCase(), f.value))
    case 'quant':
      return formats(row).some((q) => named(q, f.value))
    case 'task':
      // A whole kind is that kind and nothing else: by prefix, `task:text` took
      // in text-to-speech. Anything else is a kind half typed, or a hub tag.
      if (KINDS.some((k) => k.id === f.value)) return row.kind === f.value
      return (
        row.kind?.startsWith(f.value) === true ||
        row.pipelineTag?.toLowerCase().startsWith(f.value) === true
      )
    case 'engine':
      return row.deployments.some(
        (d) => !TERMINAL.has(d.state) && (d.runtime ?? '').toLowerCase().startsWith(f.value),
      )
  }
}

/** Two values of one key widen, two keys narrow: `task:text task:vision` is
 *  either kind, `task:text on:a` is text models on a. Requiring every filter
 *  made a second pick in a group empty the list, because no model is two
 *  quants. */
export function passes(row: ModelRow, filters: QueryFilter[], fctx: FilterContext = {}): boolean {
  return [...new Set(filters.map((f) => f.key))].every((key) =>
    filters.some((f) => f.key === key && rowPasses(row, f, fctx)),
  )
}

export const ENGINES: string[] = RUNTIME_OPTIONS.map((o) => o.value).filter(servesOnCluster)

/** Quant spellings across the list, most common first, so the completion
 *  offers what this cluster actually has rather than a fixed table. */
export function quantValues(rows: ModelRow[]): string[] {
  const count = new Map<string, number>()
  for (const r of rows) {
    for (const q of formats(r)) count.set(q, (count.get(q) ?? 0) + 1)
  }
  return [...count.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([q]) => q)
}

export const modelCount = (n: number) => `${n.toLocaleString()} ${n === 1 ? 'model' : 'models'}`

/** A filter in the words the menu and the chips use. */
function filterLabel(f: QueryFilter): string {
  switch (f.key) {
    case 'fits':
      return 'Fits'
    case 'pinned':
      return 'Pinned'
    case 'on':
      return f.value
    case 'quant':
      return f.value.toUpperCase()
    case 'task':
      return KINDS.find((k) => k.id === f.value)?.label ?? f.value
    case 'engine':
      return runtimeName(f.value)
  }
}

export interface FilterChip {
  key: QueryFilter['key']
  label: string
}

/** The query as the bar draws it: finished filters as chips, one per key, and
 *  the rest as the text still being typed. A filter is finished once a space
 *  follows it, unless the caret (`at`) is still on it: typed in front of other
 *  words, `on:` and then `on:s` already have one. `chips` then `text` is the
 *  query again, so the query string stays the one place a filter lives. */
export function splitBar(query: string, at: number | null = null): { tokens: string[]; chips: FilterChip[]; text: string } {
  const tokens: string[] = []
  const text = query.replace(/(\S+)\s+/g, (chunk, word: string, start: number) => {
    const typing = at != null && at >= start && at <= start + word.length
    if (typing || !parseQuery(word).filters.length) return chunk
    tokens.push(word)
    return ''
  })
  const labels = new Map<QueryFilter['key'], string[]>()
  for (const f of parseQuery(tokens.join(' ')).filters) {
    const said = labels.get(f.key) ?? []
    const label = filterLabel(f)
    labels.set(f.key, said.includes(label) ? said : [...said, label])
  }
  return {
    tokens,
    chips: [...labels].map(([key, said]) => ({ key, label: said.join(' or ') })),
    text: text.trimStart(),
  }
}

/** Chips and box text back into one query. */
export function joinBar(tokens: string[], text: string): string {
  return [...tokens, text].join(' ')
}

/** A query read back from a link or a recent search, as the bar wants it: a
 *  filter at the end is finished, so it comes back as a chip. */
export function asBar(query: string | null): string {
  const q = (query ?? '').trim()
  return q && splitBar(`${q} `).text.trim() !== splitBar(q).text.trim() ? `${q} ` : q
}

/** Ticks a filter, or unticks it however it was typed. */
export function toggleFilter(query: string, token: string): string {
  const wanted = parseQuery(token).filters[0]!
  const same = (word: string) => {
    const f = parseQuery(word).filters[0]
    return f != null && sameFilter(f, wanted)
  }
  const words = query.split(/\s+/).filter(Boolean)
  const { tokens, text } = splitBar(words.filter((w) => !same(w)).join(' ') + ' ')
  return joinBar(words.some(same) ? tokens : [...tokens, token], text.trimEnd())
}

/** The query without one chip. */
export function withoutChip(query: string, key: QueryFilter['key']): string {
  const { tokens, text } = splitBar(query)
  return joinBar(
    tokens.filter((t) => parseQuery(t).filters[0]?.key !== key),
    text,
  )
}

/** One pickable filter in the Filters menu. */
export interface FilterChoice {
  token: string
  label: string
  /** How many models the list would show with this picked. */
  count: number
  on: boolean
}

export interface FilterMenuSection {
  title: string
  note: string
  choices: FilterChoice[]
}

/** Most quants the menu lists; the rest are a `quant:` away in the box. */
const MENU_QUANTS = 8

export const sameFilter = (a: QueryFilter, b: QueryFilter) =>
  a.key === b.key && ('value' in a ? a.value : '') === ('value' in b ? b.value : '')

/** The Filters menu: one column per question, each choice with the number of
 *  models picking it would show. `count` is the list's own function, so the
 *  menu cannot promise rows the list then hides. Within a column the counts
 *  ignore that column's other ticks, because ticks there add up.
 *
 *  A choice that would show nothing is left out unless it is ticked, when it
 *  has to stay to be unticked. */
export function filterMenu(
  ctx: { nodes: { id: string }[]; rows: ModelRow[]; filters: QueryFilter[] },
  count: (filters: QueryFilter[]) => number,
): FilterMenuSection[] {
  const choice = (token: string): FilterChoice => {
    const mine = parseQuery(token).filters[0]!
    const others = ctx.filters.filter((f) => f.key !== mine.key)
    return {
      token,
      label: filterLabel(mine),
      count: count([...others, mine]),
      on: ctx.filters.some((f) => sameFilter(f, mine)),
    }
  }
  const live = (choices: FilterChoice[]) => choices.filter((c) => c.count > 0 || c.on)
  return [
    {
      title: 'Status',
      // The one column whose two choices are two questions.
      note: 'tick both to need both',
      choices: live([choice('fits'), choice('pinned')]),
    },
    {
      title: 'On a machine',
      note: 'running or downloaded',
      choices: live(ctx.nodes.map((n) => choice(`on:${n.id}`))),
    },
    {
      title: 'Kind',
      note: 'what it’s for',
      choices: live(KINDS.map((k) => choice(`task:${k.id}`))),
    },
    {
      title: 'Quant',
      note: 'weight format',
      choices: live(quantValues(ctx.rows).map((q) => choice(`quant:${q}`)))
        .sort((a, b) => Number(b.on) - Number(a.on) || b.count - a.count)
        .slice(0, MENU_QUANTS),
    },
    {
      title: 'Running on',
      note: 'engine in use',
      choices: live(ENGINES.map((e) => choice(`engine:${e}`))),
    },
  ].filter((s) => s.choices.length > 0)
}

/** What was searched for, for a person: "BF16 and “qwen 8b”". */
export function describeQuery(query: string): string {
  const { chips, text } = splitBar(`${query} `)
  return [...chips.map((c) => c.label), ...(text.trim() ? [`“${text.trim()}”`] : [])].join(' and ')
}
