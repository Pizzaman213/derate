// The search box's grammar: plain words, four typed filters, and a pasted
// Hugging Face link. Pure and data-only (suggestions carry actions as data,
// never closures) so `query.check.mjs` can drive it without a browser.

import { KINDS } from './kinds'
import {
  band,
  fitsNow,
  hitRanges,
  matches,
  nameMatches,
  TERMINAL,
  type Band,
  type ModelRow,
} from './rows'
import { bandWord, gib } from './verdictView'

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

/** What a filter needs beyond the row: the server's pin list. */
export interface FilterContext {
  pins?: ReadonlySet<string>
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

function valueKey(token: string): { key: ValueKey; value: string } | null {
  const i = token.indexOf(':')
  if (i < 0) return null
  const key = token.slice(0, i).toLowerCase()
  if (!(VALUE_KEYS as readonly string[]).includes(key)) return null
  return { key: key as ValueKey, value: token.slice(i + 1) }
}

/** The pasted link in the box, if there is one. Looked for word by word, so a
 *  link still opens with a filter already in the bar. */
const linkIn = (text: string) =>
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
  switch (f.key) {
    case 'fits':
      return fitsNow(row)
    case 'pinned':
      return fctx.pins?.has(row.model_id) === true
    case 'on':
      return (
        row.deployments.some((d) => d.node_ids.some((n) => n.toLowerCase().includes(f.value))) ||
        row.cachedOn.some((n) => n.toLowerCase().includes(f.value))
      )
    case 'quant':
      return [row.dtype, row.nativeDtype, row.quantHint].some(
        (q) => q != null && q.toLowerCase().includes(f.value),
      )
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

export interface Suggestion {
  /** `offer` is a filter the words might mean, so nothing but picking it takes it. */
  kind: 'filter' | 'offer' | 'model' | 'link' | 'recent'
  text: string
  note: string
  hits: [number, number][]
  /** A model suggestion's band, for its verdict lamp. */
  band?: Band
  action: { type: 'query'; query: string } | { type: 'open'; modelId: string; quant: string | null }
}

export interface SuggestionSection {
  title: string
  items: Suggestion[]
}

const ENGINES = ['vllm', 'sglang', 'tts', 'llamacpp']
const ENGINE_LABEL: Record<string, string> = {
  vllm: 'vLLM',
  sglang: 'SGLang',
  tts: 'derate tts',
  llamacpp: 'llama.cpp',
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

/** Quant spellings across the list, most common first, so the completion
 *  offers what this cluster actually has rather than a fixed table. */
function quantValues(rows: ModelRow[]): [string, number][] {
  const count = new Map<string, number>()
  for (const r of rows) {
    const seen = new Set<string>()
    for (const q of [r.dtype, r.nativeDtype, r.quantHint]) {
      if (!q) continue
      const low = q.toLowerCase()
      if (seen.has(low)) continue
      seen.add(low)
      count.set(low, (count.get(low) ?? 0) + 1)
    }
  }
  return [...count.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
}

const modelCount = (n: number) => `${n} ${n === 1 ? 'model' : 'models'}`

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
      return ENGINE_LABEL[f.value] ?? f.value
  }
}

export interface FilterChip {
  key: QueryFilter['key']
  label: string
}

/** The query as the bar draws it: finished filters as chips, one per key, and
 *  the rest as the text still being typed. A filter is finished once a space
 *  follows it. `chips` then `text` is the query again, so the query string
 *  stays the one place a filter lives. */
export function splitBar(query: string): { tokens: string[]; chips: FilterChip[]; text: string } {
  const tokens: string[] = []
  const text = query.replace(/(\S+)\s+/g, (chunk, word: string) => {
    if (!parseQuery(word).filters.length) return chunk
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
  const same = (word: string) => word.toLowerCase() === token.toLowerCase()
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

const sameFilter = (a: QueryFilter, b: QueryFilter) =>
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
      note: 'right now',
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
      choices: live(quantValues(ctx.rows).map(([q]) => choice(`quant:${q}`)))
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

/** Filters a plain word could mean: "vision" is a kind, "bf16" a quant, a
 *  machine's name that machine. Offered and never applied, because the same
 *  word may be the model's name; taking one swaps the word for the filter. */
function filterOffers(text: string, ctx: { nodes: SuggestNode[]; rows: ModelRow[] }): Suggestion[] {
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
    ...ENGINES.map((e) => ({ token: `engine:${e}`, label: `Running on ${ENGINE_LABEL[e] ?? e}`, says: [e] })),
    ...quantValues(ctx.rows).map(([q]) => ({ token: `quant:${q}`, label: `${q.toUpperCase()} weights`, says: [q] })),
  ]
  const parts = text.split(/\s+/).filter(Boolean)
  const out: Suggestion[] = []
  parts.forEach((part, i) => {
    const word = part.toLowerCase()
    if (parseQuery(part).filterTokens.length) return
    for (const p of pool) {
      // Two letters name a quant (q4) and nothing else: "to" is in two labels.
      if (word.length < (p.token.startsWith('quant:') ? 2 : 3)) continue
      if (!p.says.some((s) => s.startsWith(word))) continue
      const token = parseQuery(p.token).filters
      const n = ctx.rows.filter((r) => passes(r, token)).length
      if (!n) continue
      out.push({
        kind: 'offer',
        text: p.label,
        note: modelCount(n),
        hits: [],
        action: { type: 'query', query: [...parts.slice(0, i), p.token, ...parts.slice(i + 1)].join(' ') + ' ' },
      })
    }
  })
  return out.slice(0, 4)
}

/** Searches worth offering again, newest first. */
const RECENTS = 5

export function withRecent(recent: string[], query: string): string[] {
  const q = query.trim().replace(/\s+/g, ' ')
  if (!q || linkIn(q)) return recent
  return [q, ...recent.filter((r) => r.toLowerCase() !== q.toLowerCase())].slice(0, RECENTS)
}

/** What was searched for, for a person: "BF16 and “qwen 8b”". */
export function describeQuery(query: string): string {
  const { chips, text } = splitBar(`${query} `)
  return [...chips.map((c) => c.label), ...(text.trim() ? [`“${text.trim()}”`] : [])].join(' and ')
}

export function suggest(
  text: string,
  ctx: { nodes: SuggestNode[]; rows: ModelRow[]; pins?: ReadonlySet<string>; recent?: string[] },
): SuggestionSection[] {
  if (!text.trim())
    return ctx.recent?.length
      ? [
          {
            title: 'Recent searches',
            items: ctx.recent.map((q) => ({
              kind: 'recent',
              text: describeQuery(q),
              note: '',
              hits: [],
              action: { type: 'query', query: asBar(q) },
            })),
          },
        ]
      : []
  const link = linkIn(text)
  if (link) {
    const known = ctx.rows.some((r) => r.model_id === link.repo)
    return [
      {
        title: 'From this link',
        items: [
          {
            kind: 'link',
            text: link.repo + (link.quant ? ' · ' + link.quant : ''),
            note: known
              ? 'already known to this cluster'
              : `Added ${link.repo} from the link. derate reads its config next, then checks the fit.`,
            hits: [],
            action: { type: 'open', modelId: link.repo, quant: link.quant },
          },
        ],
      },
    ]
  }

  const sections: SuggestionSection[] = []
  const last = /\s$/.test(text) ? '' : (text.split(/\s+/).pop() ?? '')
  const head = text.slice(0, text.length - last.length)

  const kv = valueKey(last)
  if (kv) {
    const prefix = kv.value.toLowerCase()
    const pool: { value: string; note: string }[] =
      kv.key === 'on'
        ? ctx.nodes.map((n) => ({
            value: n.id,
            note: `${gib(n.freeBytes)} free · ${n.running} running`,
          }))
        : kv.key === 'quant'
          ? quantValues(ctx.rows).map(([q, n]) => ({ value: q, note: modelCount(n) }))
          : kv.key === 'engine'
            ? ENGINES.map((v) => ({ value: v, note: '' }))
            : KINDS.map((k) => ({ value: k.id, note: k.label }))
    const items = pool
      .filter((c) => c.value.toLowerCase().startsWith(prefix) && c.value.toLowerCase() !== prefix)
      .slice(0, 6)
      .map<Suggestion>((c) => ({
        kind: 'filter',
        text: `${kv.key}:${c.value}`,
        note: c.note,
        hits: [],
        action: { type: 'query', query: `${head}${kv.key}:${c.value} ` },
      }))
    if (items.length) sections.push({ title: 'Finish the filter', items })
  }

  if (last.length >= 2) {
    const low = last.toLowerCase()
    const items = KEYWORDS.filter((k) => k.word.startsWith(low) && k.word !== low).map<Suggestion>(
      (k) => ({
        kind: 'filter',
        text: k.word,
        note: k.note,
        hits: [],
        action: { type: 'query', query: head + k.word + (k.word.endsWith(':') ? '' : ' ') },
      }),
    )
    if (items.length) sections.push({ title: 'Filters', items })
  }

  const offered = filterOffers(text, ctx)
  if (offered.length) sections.push({ title: 'Show only', items: offered })

  const q = parseQuery(text)
  if (q.words) {
    const hits = ctx.rows.filter(
      (r) => matches(r, q.words) && passes(r, q.filters, { pins: ctx.pins }),
    )
    const local = (r: ModelRow) => r.where.includes('running') || r.where.includes('ondisk')
    // What is called that first, then what is already here.
    const rank = (r: ModelRow) => (nameMatches(r, q.words) ? 0 : 2) + (local(r) ? 0 : 1)
    const ordered = [...hits].sort((a, b) => rank(a) - rank(b)).slice(0, 6)
    const items = ordered.map<Suggestion>((r) => {
      const b = band(r)
      const nodes =
        b === 'running'
          ? [
              ...new Set(
                r.deployments.filter((d) => !TERMINAL.has(d.state)).flatMap((d) => d.node_ids),
              ),
            ].join(', ')
          : ''
      return {
        kind: 'model',
        text: r.model_id,
        note: bandWord(b, r.checking).label + (nodes ? ' · ' + nodes : ''),
        hits: hitRanges(r.model_id, q.words),
        band: b,
        action: { type: 'open', modelId: r.model_id, quant: null },
      }
    })
    if (items.length) sections.push({ title: `Models matching “${q.words}”`, items })
  }
  return sections
}
