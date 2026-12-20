import { useCallback, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import type { LaunchRequest, ModelKind, Profile } from '../api/types'
import { useModalKeys } from '../components/focusTrap'
import { SheetBar } from '../components/SheetBar'
import { useRouter } from '../state/router'
import { usePhone } from '../state/usePhone'
import { useBackend } from '../state/backend'
import { useCluster, useMemoryReport } from '../state/resources'
import { useMetrics } from '../state/metrics'
import type { CustomServe } from '../state/customServes'
import { TERMINAL, type ModelRow } from './models/rows'
import type { HubSort, Sort } from './models/sorts'
import { useModelList, type HubSource } from './models/useModelList'
import { useModelSearch } from './models/useModelSearch'
import { countQuery, isListView, waysOut, type ListView, type WayOut } from './models/views'
import { asBar, filterMenu } from './models/query'
import { ModelToolbar } from './models/ModelToolbar'
import { DownloadsPanel, useDownloadsBadge } from './models/DownloadsPanel'
import { ModelRows, ListCaption, WaysOut, emptyNote } from './models/ModelRows'
import { HubCards } from './models/HubCards'
import { ProfilesList } from './models/ProfilesList'
import { ProviderAddDialog } from '../components/ProviderAddDialog'
import { WorthTrying } from './models/WorthTrying'
import { ModelPane } from './models/ModelPane'
import { SplitHandle, useSideWidth } from './models/SplitHandle'
import { UnchosenBanner } from './models/UnchosenBanner'
import { CustomServesCard } from './models/CustomServes'

const VIEW_KEY = 'derate.models.view'

/** A model opened from the list has no size and no machines yet. What the URL
 *  names was chosen for the last model, and `navigate` keeps what it is not told
 *  to clear, so it would be planned as if chosen for this one. */
const FRESH = {
  dest: 'models', context: null, concurrency: null, on: null, gpus: null, tp: null, pp: null, ep: null,
} as const

/** Models: what you could run here, as a list beside one model's detail.
 *
 *  The list is ONE merged list (`useModelList`) seen through five views; the
 *  detail is one model's session (`ModelPane`). They share the URL and nothing
 *  else: the model is the path (`/models/<id>`), the numbers a verdict is
 *  taken at are `?ctx=`/`?seq=`, and the machines are `?on=` -- so a link is
 *  the whole question, and the list's bands and the pane's verdict are always
 *  answering it at the same numbers. */
export function ModelsTab() {
  const { route, navigate } = useRouter()
  const cluster = useCluster()
  const memory = useMemoryReport()
  // One metrics subscription for the whole list; running rows read their
  // engine's frame out of this map rather than subscribing per row.
  const { frame } = useMetrics()
  const live = useMemo(
    () => new Map((frame?.deployments ?? []).map((m) => [m.deployment_id, m])),
    [frame],
  )

  const { query, setQuery, recent, remember } = useModelSearch()
  // Which view, remembered: what somebody comes here to do does not change
  // between visits. The old `cards`/`rows` values fail validation and land on
  // the default.
  const [view, setViewState] = useState<ListView>(() => {
    const stored = window.localStorage.getItem(VIEW_KEY)
    return isListView(stored) ? stored : 'fits'
  })
  const setView = (v: ListView) => {
    setViewState(v)
    window.localStorage.setItem(VIEW_KEY, v)
  }
  const [sort, setSort] = useState<Sort>('fits')
  const [hubSort, setHubSort] = useState<HubSort>('trending')
  const [showWont, setShowWont] = useState(false)
  const [showDownloads, setShowDownloads] = useState(false)
  const [onlyFits, setOnlyFits] = useState(false)
  const [hubSource, setHubSource] = useState<HubSource>('original')
  const [hubKind, setHubKind] = useState<ModelKind | 'all'>('all')
  const [addingProvider, setAddingProvider] = useState(false)
  const closeAddProvider = useCallback(() => setAddingProvider(false), [])
  // A saved setup the Profiles view's Load handed over, applied by the pane's
  // session once its ladder lands. `seq` remounts the pane so loading a
  // profile for the model already open applies it too.
  const [pendingRequest, setPendingRequest] = useState<{
    request: LaunchRequest
    profile: Profile | null
    seq: number
  } | null>(null)
  const { backend, invalidate } = useBackend()
  const [pinError, setPinError] = useState<string | null>(null)
  // Seeds the custom-command field for the model the custom-serves box just
  // opened. Component state, not URL: a one-time choice made on the way in.
  const [pendingCustomCommand, setPendingCustomCommand] = useState<string | undefined>(undefined)
  // The quantization a pasted link named, preferred when the ladder lands.
  const [pendingQuant, setPendingQuant] = useState<string | null>(null)
  const [linkNote, setLinkNote] = useState('')

  const list = useModelList(query, sort, view, showWont, {
    source: hubSource,
    kind: hubKind,
    onlyFits,
    sort: hubSort,
  })

  const togglePin = (modelId: string) => {
    const current = [...list.pins]
    const next = list.pins.has(modelId)
      ? current.filter((id) => id !== modelId)
      : [...current, modelId]
    setPinError(null)
    backend
      .setPins(next)
      .then(() => invalidate())
      .catch((e: unknown) => setPinError(e instanceof Error ? e.message : String(e)))
  }

  const loadProfile = (p: Profile) => {
    setPendingCustomCommand(undefined)
    setPendingQuant(null)
    setPendingRequest((prev) => ({ request: p.request, profile: p, seq: (prev?.seq ?? 0) + 1 }))
    navigate({ dest: 'models', model: p.model_id })
  }
  const badge = useDownloadsBadge()
  const [side, setSide] = useSideWidth()
  const splitRef = useRef<HTMLDivElement>(null)
  // The page's height outside the panes -- everything above the split plus
  // <main>'s own gutter below it -- so the panes run to the bottom of the
  // window instead of stopping at a fixed share of it. Re-measured when
  // anything above changes height (a link note, the downloads panel).
  const [chrome, setChrome] = useState(0)
  useLayoutEffect(() => {
    const el = splitRef.current
    if (!el) return
    const measure = () => {
      const main = el.closest('main')
      // main's own bottom padding, read from its style: its box has a
      // min-height, so measuring its bottom edge would feed the panes'
      // height back into this number.
      const below = main ? parseFloat(getComputedStyle(main).paddingBottom) || 0 : 0
      setChrome(Math.ceil(el.getBoundingClientRect().top + window.scrollY + below))
    }
    measure()
    // <main>, not <body>: the body is pinned to the window's height, so it
    // never resizes when the toolbar above the split grows.
    const ro = new ResizeObserver(measure)
    ro.observe(el.closest('main') ?? document.body)
    window.addEventListener('resize', measure)
    return () => {
      ro.disconnect()
      window.removeEventListener('resize', measure)
    }
  }, [])

  const selected = route.model
  // Replace, so Back leaves the tab rather than reopening what you just closed.
  const closeModel = () => navigate({ model: null }, { replace: true })
  // On a phone the open model covers the list instead of sitting beside it.
  // Same element either way, so turning the phone keeps the session (and the
  // launch being set up in it), and the list keeps its place underneath.
  const phone = usePhone()
  const paneRef = useRef<HTMLDivElement>(null)
  const over = phone && selected != null && route.dest === 'models'
  useModalKeys(paneRef, over, closeModel)

  // The model already open keeps what was chosen for it.
  const openModel = (model: string) => navigate(model === selected ? { dest: 'models', model } : { ...FRESH, model })

  const open = (row: ModelRow) => {
    // A normal open is never a replay of a custom serve or a pasted link.
    setPendingCustomCommand(undefined)
    setPendingQuant(null)
    setPendingRequest(null)
    remember(query)
    openModel(row.model_id)
  }

  // From a suggestion or a pasted link. A link names a repository that may be
  // known nowhere else, so the pane opens on it cold and resolves it.
  const onOpen = (modelId: string, quant: string | null, fromLink: boolean) => {
    setPendingCustomCommand(undefined)
    setPendingQuant(quant)
    setPendingRequest(null)
    openModel(modelId)
    if (fromLink) {
      const repo = list.parsed.link?.repo ?? modelId
      const known = list.rows.some((r) => r.model_id === repo)
      setLinkNote(
        known
          ? `Opened ${repo}${quant ? ` at ${quant}` : ''} from the link.`
          : `Added ${repo} from the link. derate reads its config next, then checks the fit.`,
      )
      setQuery('')
    }
  }

  // Reopens the model a custom serve was launched on, with its command ready
  // to replay. The coordinator picks the numbers, as for a model opened cold.
  const openCustomServe = (serve: CustomServe) => {
    setPendingCustomCommand(serve.command)
    setPendingQuant(null)
    setPendingRequest(null)
    navigate({ ...FRESH, model: serve.modelId })
  }

  const suggestNodes = useMemo(() => {
    const free = new Map((memory.data?.nodes ?? []).map((m) => [m.node_id, m.allocatable ?? null]))
    return (cluster.data?.nodes ?? []).map((n) => {
      const id = n.profile.node_id
      const running = list.rows.filter((r) =>
        r.deployments.some((d) => !TERMINAL.has(d.state) && d.node_ids.includes(id)),
      ).length
      return { id, freeBytes: free.get(id) ?? null, running }
    })
  }, [cluster.data, memory.data, list.rows])

  // Worked out only for an empty list; every step counts the whole list again.
  const ways = useMemo(
    () =>
      list.shownCount || (!query.trim() && view !== 'hub') ? [] : waysOut(list.rows, query, list.scope),
    [list.shownCount, list.rows, list.scope, query, view],
  )
  const pane = useRef<HTMLDivElement>(null)
  const takeWayOut = (w: WayOut) => {
    if ('view' in w) setView(w.view)
    else if ('query' in w) setQuery(asBar(w.query))
    else {
      if (w.hub.kind) setHubKind(w.hub.kind)
      if (w.hub.onlyFits === false) setOnlyFits(false)
    }
    // The button pressed is gone with the empty list, and the focus with it.
    pane.current?.focus()
  }
  const context = useMemo(
    () => ({
      nodes: suggestNodes,
      rows: list.rows,
      pins: list.pins,
      whole: list.scope.whole,
      recent,
      count: (q: string) => countQuery(list.rows, q, list.scope),
    }),
    [suggestNodes, list.rows, list.pins, list.scope, recent],
  )

  return (
    <div className="mdl-tab">
      <ModelToolbar
        query={query}
        onQuery={setQuery}
        context={context}
        onSearched={remember}
        view={view}
        onView={setView}
        counts={list.counts}
        sort={sort}
        onSort={setSort}
        hubSort={hubSort}
        onHubSort={setHubSort}
        filterTokens={list.parsed.filterTokens}
        menu={() => filterMenu({ nodes: suggestNodes, rows: list.rows, filters: list.parsed.filters }, list.countWith)}
        shownCount={list.shownCount}
        showDownloads={showDownloads}
        onShowDownloads={setShowDownloads}
        downloadsBadge={badge}
        onOpen={onOpen}
        linkNote={linkNote}
        onDismissLinkNote={() => setLinkNote('')}
        onAddProvider={() => setAddingProvider(true)}
      />

      {addingProvider ? (
        <ProviderAddDialog
          providers={list.providers.data ?? []}
          kinds={list.providerKinds.data ?? []}
          onClose={closeAddProvider}
        />
      ) : null}

      {showDownloads ? <DownloadsPanel providerKinds={list.providerKinds.data} /> : null}

      <div
        ref={splitRef}
        // Nothing open: the list takes the whole width. The placeholder pane
        // beside it said only "pick a model" and cost half the page.
        className={selected ? 'mdl-split' : 'mdl-split mdl-split-solo'}
        style={{ '--mdl-side': `${side * 100}%`, '--mdl-chrome': `${chrome}px` } as CSSProperties}
      >
        <div ref={pane} className="card2 mdl-pane" id="mt-panel" tabIndex={-1}>
          {/* A provider serving its whole catalogue because nobody ever chose.
              A statement about which rows are on the API, so it belongs to
              the view that is about providers. */}
          {view === 'providers' ? <UnchosenBanner providers={list.providers.data} /> : null}

          <CustomServesCard onReuse={openCustomServe} />

          {pinError ? <p className="label mdl-fatal">{pinError}</p> : null}

          {view === 'profiles' ? (
            <ProfilesList
              profiles={list.profiles}
              shown={list.shownProfiles}
              query={query}
              ways={<WaysOut ways={ways} onPick={takeWayOut} />}
              onLoad={loadProfile}
            />
          ) : view === 'hub' ? (
            <HubCards
              rows={list.groups.flatMap((g) => g.rows)}
              query={query}
              listed={list.scope.hub.ids.size}
              unchecked={list.unchecked}
              holdsKey={list.holdsKey}
              failure={list.problems.find((p) => p.name === 'huggingface')?.message ?? null}
              ways={<WaysOut ways={ways} onPick={takeWayOut} />}
              selectedId={selected}
              onOpen={open}
              loading={list.searching || list.loading}
              onlyFits={onlyFits}
              onOnlyFits={setOnlyFits}
              source={hubSource}
              onSource={setHubSource}
              kind={hubKind}
              onKind={setHubKind}
            />
          ) : (
            <>
              <ModelRows
                live={live}
                groups={list.groups}
                pinnedGroup={list.pinnedGroup}
                hubOnlyGroup={list.hubOnlyGroup}
                pins={list.pins}
                onTogglePin={togglePin}
                view={view}
                words={list.parsed.words}
                narrowed={list.parsed.words !== '' || list.parsed.filters.length > 0}
                selectedId={selected}
                onOpen={open}
                loading={list.loading}
                fatal={list.fatal}
                emptyNote={emptyNote(query, list.searching, view)}
                waysOut={ways}
                onWayOut={takeWayOut}
                wontCount={list.wontCount}
                showWont={showWont}
                onShowWont={setShowWont}
                caption={
                  <ListCaption
                    capacity={list.capacity}
                    cap={list.cap}
                    problems={list.problems}
                    hits={list.hits}
                  />
                }
              />
              {view === 'fits' && !query.trim() ? (
                <WorthTrying
                  rows={list.worthTrying}
                  onOpen={open}
                  onBrowse={() => {
                    setView('hub')
                    setOnlyFits(true)
                  }}
                />
              ) : null}
            </>
          )}
        </div>

        {selected ? (
          <>
            <SplitHandle width={side} onWidth={setSide} container={splitRef} />

            {/* Keyed on the id so switching models remounts rather than
                letting the previous model's session linger under the new
                heading while its own requests are still in flight. The
                debounced numbers, not the raw URL: the same pair the capacity
                walk is asked for, so the list's bands and this pane's verdict
                answer one question. */}
            <div
              ref={paneRef}
              className="card2 mdl-pane mdl-open"
              {...(over ? { role: 'dialog', 'aria-modal': true, 'aria-label': selected, tabIndex: -1 } : {})}
            >
              <SheetBar title="Model" onClose={closeModel} />
              <ModelPane
                key={`${selected}#${pendingRequest?.seq ?? 0}`}
                modelId={selected}
                context={list.capContext}
                concurrency={list.capConcurrency}
                providers={list.providers.data}
                providerKinds={list.providerKinds.data}
                catalogues={list.catalogues.data?.byProvider ?? null}
                catalogueErrors={list.catalogues.data?.failed ?? null}
                // Open on the routing side for a row that exists only because a
                // provider publishes it: there is nothing here to run.
                preferRoute={list.rows.find((r) => r.model_id === selected)?.unservedOnly === true}
                initialCustomCommand={pendingCustomCommand}
                preferQuant={pendingQuant}
                initialRequest={
                  pendingRequest && pendingRequest.profile?.model_id === selected
                    ? { request: pendingRequest.request, profile: pendingRequest.profile }
                    : undefined
                }
                row={list.rows.find((r) => r.model_id === selected) ?? null}
                onClose={closeModel}
              />
            </div>
          </>
        ) : null}
      </div>
    </div>
  )
}
