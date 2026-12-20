import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  useCapacity,
  useModelRegistry,
  useProviderCatalogues,
  useProviderKinds,
  useProviders,
  usePins,
  useProfiles,
  useStorage,
} from '../../state/resources'
import { useBackend } from '../../state/backend'
import { useRouter } from '../../state/router'
import { usePlacement } from '../../state/placement'
import type { CapacityReport, ModelKind, ModelSearchResponse } from '../../api/types'
import { namedPlacement } from './ladder'
import { pullableProviders } from './pullTargets'
import { KINDS } from './kinds'
import { parseQuery, wholeNames, type QueryFilter } from './query'
import { profilesShown } from './profiles'
import { mayKeep } from './suggest'
import { groupRows, type Group, type HubSort, type Sort } from './sorts'
import {
  countShown,
  LIST_VIEWS,
  type ListCounts,
  type ListScope,
  type ListView,
  queriedRows,
  uncheckedCount,
  unjudged,
  viewCount,
  visibleRows,
} from './views'
import {
  band,
  cacheIndex,
  capacityIndex,
  decorate,
  registryRows,
  withHubHits,
  type Band,
  type ModelRow,
} from './rows'

/** How many verdict-less rows one settled question is allowed to resolve.
 *
 *  Each one is a hub round trip on a cold cache, so this is a real cost, not a
 *  render budget. Ten is about a screenful: the rows somebody is actually
 *  looking at get a real answer and everything below them keeps saying "not
 *  checked", which is true. Raising it does not make the screen better, it
 *  makes the hub angrier. */
export const AUTO_CHECK = 10

const EMPTY_SET: ReadonlySet<string> = new Set()

/** The Hugging Face view's own narrowing, sent to the hub search. */
export interface HubFilters {
  /** `unsloth` for the Unsloth quants source; absent for original repos. */
  author?: string
  /** A pipeline tag, e.g. `text-generation`; absent for every task. */
  task?: string
}

/** The Hugging Face view's controls. */
export interface HubControls {
  source: HubSource
  kind: ModelKind | 'all'
  onlyFits: boolean
  sort: HubSort
}

/** Where hub results come from: original publishers, or Unsloth's quants. */
export type HubSource = 'original' | 'unsloth'

function hubFilters({ source, kind }: HubControls): HubFilters {
  const task = KINDS.find((k) => k.id === kind)?.task
  return {
    ...(source === 'unsloth' ? { author: 'unsloth' } : {}),
    ...(task ? { task } : {}),
  }
}

/** The order a hub-only group draws in: what fits first, best to worst, then
 *  everything nobody has judged yet (index -1, sorted last below). */
const HUB_ORDER: Band[] = ['fits', 'degraded', 'smaller', 'notnow', 'wont']

/** Which machines a report was taken on, in words.
 *
 *  Named rather than counted. "one machine" was the old apology's phrasing and
 *  it is exactly what somebody cannot check: the whole complaint was that the
 *  screen would not say WHICH. A degree above 1 is stated too, because two
 *  machines sharded and two machines considered separately are different
 *  answers with the same node list. */
export function machinesPhrase(report: CapacityReport): string {
  return namedPlacement(
    report.nodes ?? [],
    { tensor_parallel: Math.max(...(report.tensor_parallel ?? [1]), 1) },
    'no machine',
  )
}

/** Models: what you could run here, and what each quantization of it costs.
 *
 *  ONE list. It used to be five mutually-exclusive source tabs, and the split
 *  cost the screen the question a picker exists to answer: "who can serve me
 *  this model, and can I run it myself?" So the sources became facets of one
 *  row, folded server side by `GET /api/models` over all five sources at one
 *  instant, and `decorate` joins fit and cache once, afterwards. The views
 *  below are lenses over that one list, never separate fetches.
 *
 *  Rows are banded by the fit gate's verdict, from `GET /api/capacity`;
 *  nothing here recomputes a fit. A hub hit nobody has resolved has no answer
 *  at all, so the first ten such rows on screen are resolved in one batched
 *  request as the list settles and the rest keep a hollow lamp. */
export function useModelList(
  query: string,
  sort: Sort,
  view: ListView,
  showWont: boolean,
  hub: HubControls,
) {
  const pinsRes = usePins()
  const pins = useMemo<ReadonlySet<string>>(() => new Set(pinsRes.data ?? []), [pinsRes.data])
  // Every profile, for the Profiles view and its count.
  const profiles = useProfiles(null)
  const registry = useModelRegistry()
  const providers = useProviders()
  // Mounted once here for the same reason `providers` is: `useResource` does
  // not deduplicate, so a copy in the pane and another in the pull card would
  // be two intervals asking for one static table.
  const providerKinds = useProviderKinds()
  const pullTargets = pullableProviders(providers.data, providerKinds.data)
  // What the providers publish and are NOT serving. A second call per provider,
  // and the only unfiltered provider read in the app: `/api/providers` above
  // carries just the models the allowlist lets through, which is right for
  // every other screen and is exactly why this tab could not be the place you
  // choose. Lazy -- a catalogue changes on a refresh or a pull, not on a timer.
  const catalogues = useProviderCatalogues(
    (providers.data ?? []).map((p) => p.provider_id),
  )
  const storage = useStorage()

  const { route } = useRouter()
  // The machines ticked on the detail pane's node bars, so the list bands
  // against the same hardware the ladder sizes against. Null -- the default --
  // is the coordinator's own choice.
  const { nodeIds } = usePlacement()

  // Null is the default path and means "the coordinator picks", per model,
  // from what actually fits. They stay in the URL because the question a
  // verdict answers has to travel with the verdict.
  const context = route.context
  const concurrency = route.concurrency

  // The box, read once. `words` is what gets searched and matched -- never the
  // raw text, or typing `fits` would send "fits" to the hub.
  const parsed = useMemo(() => parseQuery(query), [query])
  const words = parsed.words

  // Debounced before it becomes a request: the capacity walk resolves every
  // catalogue model against the hub, and firing one per keystroke while
  // somebody types "16384" would cost five of them.
  const [capContext, setCapContext] = useState(context)
  const [capConcurrency, setCapConcurrency] = useState(concurrency)
  const [capNodes, setCapNodes] = useState(nodeIds)
  useEffect(() => {
    const id = window.setTimeout(() => {
      setCapContext(context)
      setCapConcurrency(concurrency)
      setCapNodes(nodeIds)
    }, 450)
    return () => window.clearTimeout(id)
  }, [context, concurrency, nodeIds])

  const capacity = useCapacity(capContext, capConcurrency, capNodes)

  const { backend } = useBackend()
  const [hits, setHits] = useState<ModelSearchResponse | null>(null)
  const [searching, setSearching] = useState(false)
  const [searchError, setSearchError] = useState<string | null>(null)
  // One sequence for the whole list, bumped on every change including the
  // early return -- an answer for a query the field no longer holds must not
  // land.
  const seq = useRef(0)

  const cache = useMemo(() => cacheIndex(storage.data), [storage.data])
  // The whole question, so a batch taken at other numbers -- or on other
  // machines -- is dropped rather than shown under this caption.
  const capKey = `${capContext}/${capConcurrency}/${(capNodes ?? []).join(',')}`
  const [batch, setBatch] = useState<{ key: string; reports: CapacityReport[] }>({
    key: capKey,
    reports: [],
  })
  // Kept with the numbers they were asked at, as the answers are: a new question
  // at the same numbers leaves an earlier batch running, and its answer counts.
  const [flight, setFlight] = useState<{ key: string; ids: ReadonlySet<string> }>({ key: capKey, ids: EMPTY_SET })
  const inflight = flight.key === capKey ? flight.ids : EMPTY_SET
  const capNow = useRef(capKey)
  capNow.current = capKey
  const [batchError, setBatchError] = useState<string | null>(null)
  const asked = useRef<string | null>(null)

  // The 20s cluster-wide poll AND every targeted batch taken at these numbers,
  // folded into one index. Batches come last so a request that named a model
  // specifically wins over a walk that happened to include it.
  const cap = useMemo(
    () => capacityIndex(capacity.data, ...(batch.key === capKey ? batch.reports : [])),
    [capacity.data, batch, capKey],
  )

  // One search, always live, on the words alone -- plus, on the Hugging Face
  // view, its source, task and sort. That view searches even with an empty
  // box: it is a browse of the hub's own top models, not of this cluster.
  const { author, task } = view === 'hub' ? hubFilters(hub) : ({} as HubFilters)
  const hubSort = view === 'hub' ? hub.sort : undefined
  // The whole question a hub answer belongs to: the same words under another
  // source or sort is a different listing.
  const searchKey = `${words}\u0000${author ?? ''}\u0000${task ?? ''}\u0000${hubSort ?? ''}`
  const [hitsKey, setHitsKey] = useState<string | null>(null)
  // Asked of the box as typed: `words` is lower-cased, and a key then is not
  // the shape of one.
  const holdsKey = !mayKeep(query)
  useEffect(() => {
    const mine = ++seq.current
    const needle = words
    if ((!needle && view !== 'hub') || holdsKey) {
      setHits(null)
      setSearchError(null)
      setSearching(false)
      return
    }
    setSearching(true)
    // An unauthenticated hub is rate limited and a person types faster than it
    // answers, so this waits rather than firing per keystroke.
    const timer = window.setTimeout(() => {
      backend
        .searchModels(needle, { author, task, ...(hubSort ? { sort: hubSort } : {}) })
        .then((r) => {
          if (seq.current !== mine) return
          setHits(r)
          setHitsKey(searchKey)
          setSearchError(null)
        })
        .catch((e: unknown) => {
          if (seq.current !== mine) return
          setHits(null)
          setSearchError(e instanceof Error ? e.message : String(e))
        })
        .finally(() => {
          if (seq.current === mine) setSearching(false)
        })
    }, 450)
    return () => window.clearTimeout(timer)
  }, [backend, words, holdsKey, author, task, hubSort, view, searchKey])

  // What the hub itself answered, by id. The Hugging Face view draws exactly
  // this -- the curated catalogue rows are this cluster's shortlist, not a
  // listing, and mixed in they buried what the hub actually has.
  const hubIds = useMemo(
    () => new Set((hits?.results ?? []).filter((h) => h.origin === 'hub').map((h) => h.model_id)),
    [hits],
  )

  // Hub hits fold in here, and only here, because `/api/models/search`
  // resolves nothing: its answers are a query's, not a fact about this
  // cluster. A hit can only ever fill a gap.
  const merged = useMemo<ModelRow[]>(
    () => withHubHits(registryRows(registry.data), hits),
    [registry.data, hits],
  )

  const rows = useMemo(
    () => decorate(merged, cap, cache, inflight),
    [merged, cap, cache, inflight],
  )

  const whole = useMemo(
    () => wholeNames(rows, (storage.data?.nodes ?? []).map((n) => n.node_id)),
    [rows, storage.data],
  )
  const scope = useMemo<ListScope>(
    () => ({
      view,
      words,
      showWont,
      pins,
      whole,
      hub: { ids: hubIds, kind: hub.kind, onlyFits: hub.onlyFits },
      profiles: profiles.data ?? [],
    }),
    [view, words, showWont, pins, whole, hubIds, hub.kind, hub.onlyFits, profiles.data],
  )
  const unchecked = useMemo(() => unjudged(rows, parsed.filters, scope), [rows, parsed.filters, scope])
  // How many models the list would show under other filters, for the menu.
  const countWith = useCallback(
    (filters: QueryFilter[]) => countShown(rows, filters, scope),
    [rows, scope],
  )
  const shownProfiles = useMemo(
    () => profilesShown(scope.profiles, rows, words, parsed.filters, scope),
    [rows, words, parsed.filters, scope],
  )

  const { groups, pinnedGroup, hubOnlyGroup, wontCount, shownCount } = useMemo(() => {
    const { here: viewRows, found } = visibleRows(rows, parsed.filters, scope)
    const hubGroup: Group | null = found.length
      ? {
          key: 'hub',
          title: 'On Hugging Face',
          note: 'not downloaded yet, checked against your nodes',
          band: null,
          folds: false,
          rows: found
            .map((r, i) => {
              const rank = HUB_ORDER.indexOf(band(r))
              return { r, i, rank: rank < 0 ? HUB_ORDER.length : rank }
            })
            .sort((a, b) => a.rank - b.rank || a.i - b.i)
            .map((x) => x.r),
        }
      : null
    const wont = queriedRows(rows, parsed.filters, scope).filter(
      (r) => !r.remoteOnly && !r.unservedOnly && band(r) === 'wont',
    ).length
    // Pinned rows lead, in their own group, and leave their band's group.
    const pinnedRows = view === 'hub' ? [] : viewRows.filter((r) => pins.has(r.model_id))
    const rest = pinnedRows.length ? viewRows.filter((r) => !pins.has(r.model_id)) : viewRows
    const pinned: Group | null = pinnedRows.length
      ? { key: 'pinned', title: 'Pinned', note: null, band: null, folds: false, rows: pinnedRows }
      : null
    return {
      groups: groupRows(rest, hubSort ?? sort, words),
      pinnedGroup: pinned,
      hubOnlyGroup: hubGroup,
      wontCount: wont,
      shownCount: viewRows.length + found.length,
    }
  }, [rows, parsed.filters, scope, view, words, sort, pins, hubSort])

  const counts = useMemo(() => {
    const out = {} as ListCounts
    for (const v of LIST_VIEWS) out[v.id] = viewCount(rows, v.id, scope)
    out.unchecked = uncheckedCount(rows, scope)
    out.hub = hits && hits.sources.huggingface?.ok !== false ? hubIds.size : null
    out.profiles = profiles.data?.length ?? 0
    return out
  }, [rows, profiles.data, hits, hubIds, scope])

  // Models nothing here has touched that the gate says would run now, by how
  // many people pulled them. A suggestion, ordered by a fact on the wire.
  const worthTrying = useMemo(
    () =>
      rows
        .filter(
          (r) =>
            !r.where.includes('running') &&
            !r.where.includes('ondisk') &&
            (band(r) === 'fits' || band(r) === 'degraded'),
        )
        .sort((a, b) => (b.downloads ?? -1) - (a.downloads ?? -1))
        .slice(0, 6),
    [rows],
  )

  // ── The auto-check ────────────────────────────────────────────────────────
  //
  // A searched model has no verdict, because `/api/capacity` walks the curated
  // shortlist and nothing else. A list whose every row says "not checked" is
  // not answering the question it exists for, so the first screenful of
  // verdict-less rows is resolved in ONE batched request.
  //
  // The hard part is termination. The trigger is one batch per SETTLED
  // question -- not "there exist unchecked rows", which would re-fire for ever
  // as each batch lands and the next ten rows surface.
  //
  // Not the raw box: while a search is in flight the top rows are the PREVIOUS
  // answer's, and a batch spent on them buys verdicts for a list about to be
  // replaced.
  // Nor before the list and the coordinator's own walk have answered: claimed
  // then, the question is spent on an empty list and never asked again.
  const settled =
    !registry.loading &&
    !capacity.loading &&
    ((words === '' && view !== 'hub') || (hits != null && hitsKey === searchKey))
  const batchKey = settled ? `${query.trim()}\u0000${searchKey}\u0000${capKey}\u0000${view}` : null

  useEffect(() => {
    if (batchKey == null || asked.current === batchKey) return
    // What is on screen first, in its order, then what "fits" is holding back.
    const shown = [pinnedGroup, ...groups, hubOnlyGroup].flatMap((g) => g?.rows ?? [])
    const waiting = new Set(unchecked)
    const ids = [...new Set([...shown.filter((r) => waiting.has(r)), ...unchecked])]
      .filter((r) => !r.checking)
      // One the server could not judge goes to the back, not first again.
      .sort((a, b) => Number(a.reason != null) - Number(b.reason != null))
      .slice(0, AUTO_CHECK)
      .map((r) => r.model_id)
    // Claimed BEFORE the request, and even when there is nothing to ask, so a
    // failure or an empty answer cannot loop either.
    asked.current = batchKey
    if (!ids.length) return

    const here = () => capNow.current === capKey
    setFlight((f) => ({ key: capKey, ids: new Set([...(f.key === capKey ? f.ids : []), ...ids]) }))
    setBatchError(null)
    backend
      .capacityFor(ids, capContext, capConcurrency)
      .then((report) => {
        if (!here()) return
        setBatch((b) =>
          // Keyed on the numbers it was taken at. A verdict taken at 8k is not
          // an answer about 128k, and keeping it would put a stale band under
          // a caption naming the new numbers.
          b.key === capKey
            ? { key: capKey, reports: [...b.reports, report] }
            : { key: capKey, reports: [report] },
        )
      })
      .catch((e: unknown) => {
        if (!here()) return
        setBatchError(e instanceof Error ? e.message : String(e))
      })
      .finally(() => {
        setFlight((f) => (f.key === capKey ? { key: capKey, ids: new Set([...f.ids].filter((id) => !ids.includes(id))) } : f))
      })
  }, [batchKey, unchecked, groups, pinnedGroup, hubOnlyGroup, backend, capContext, capConcurrency, capKey])

  // A feed failing greys nothing and empties nothing: it prints one line
  // naming the feed and the server's own sentence above the list, and the
  // others still answer. Only a total blackout -- every feed failed AND there
  // is not one row to show -- is handed to the list as an error, because that
  // is the only state where the list itself has nothing to say.
  const feeds = [
    { name: 'models', r: registry },
    { name: 'storage', r: storage },
    { name: 'providers', r: providers },
  ]
  const problems: { name: string; message: string }[] = []
  for (const f of feeds) {
    if (f.r.error) problems.push({ name: f.name, message: f.r.error.message })
  }
  // The list arrives folded, so a source that failed server side leaves no
  // failed fetch here to notice. It says so in the payload instead, and each
  // sentence is the server's own.
  for (const [name, src] of Object.entries(registry.data?.sources ?? {})) {
    if (!src.ok && src.reason) problems.push({ name, message: src.reason })
  }
  // One provider's catalogue failing costs that provider's un-served rows and
  // nothing else, so it is named here beside the other feeds.
  for (const f of catalogues.data?.failed ?? []) {
    problems.push({ name: `${f.provider_id} catalogue`, message: f.message })
  }
  if (searchError) problems.push({ name: 'huggingface', message: searchError })
  else if (hits?.sources.huggingface?.ok === false && hits.sources.huggingface.note)
    problems.push({ name: 'huggingface', message: hits.sources.huggingface.note })
  if (batchError) problems.push({ name: 'capacity', message: batchError })

  const loading = rows.length === 0 && (feeds.some((f) => f.r.loading) || searching)
  const fatal =
    rows.length === 0 && problems.length >= feeds.length
      ? new Error(problems.map((p) => `${p.name}: ${p.message}`).join('\n'))
      : null

  return {
    parsed,
    rows,
    groups,
    pinnedGroup,
    hubOnlyGroup,
    countWith,
    unchecked,
    holdsKey,
    scope,
    shownCount: view === 'profiles' ? shownProfiles.length : shownCount,
    shownProfiles,
    pins,
    pinsRes,
    profiles,
    counts,
    worthTrying,
    wontCount,
    capacity,
    cap,
    capContext,
    capConcurrency,
    providers,
    providerKinds,
    catalogues,
    pullTargets,
    storage,
    hits,
    searching,
    problems,
    loading,
    fatal,
  }
}
