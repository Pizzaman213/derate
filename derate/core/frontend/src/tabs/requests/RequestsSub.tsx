import { useState, type FormEvent } from 'react'
import type { RequestsQuery } from '../../api/types'
import { Filters, FilterSelect } from '../../components/Filters'
import { Verbatim } from '../../components/Verbatim'
import { useBackend, useKeyedResource, useResource } from '../../state/backend'
import { useModels, useProviders } from '../../state/resources'
import { useRouter, type Route } from '../../state/router'
import { count } from '../keys/rows'
import { RequestDetail } from './RequestDetail'
import { RequestRows } from './RequestRows'
import { windowStart } from './servedBy'
import { withAll } from './filterOptions'

const WINDOWS = ['24h', '7d', '30d'] as const
const PAGE_SIZE = 100

const filtersForRequest = (route: Route, win: string) =>
  [win, route.fkey, route.fmodel, route.fstatus, route.ftarget, route.fprovider, route.fretried]

/** `/usage/requests`: one row per client request, cluster-wide.
 *  `/usage/requests/<id>` is that request's detail. Filters live in the URL. */
export function RequestsSub() {
  const { route } = useRouter()
  if (route.request) return <RequestDetail requestId={route.request} />
  return <RequestList />
}

function RequestList() {
  const { route, navigate } = useRouter()
  const keys = useResource((b) => b.keys(), 60_000)
  const models = useModels()
  const providers = useProviders()
  const [search, setSearch] = useState('')
  const set = (patch: Partial<Route>) => navigate(patch, { replace: true })
  const win = route.win === '7d' || route.win === '30d' ? route.win : '24h'

  const submit = (e: FormEvent) => {
    e.preventDefault()
    const id = search.trim()
    if (id) navigate({ dest: 'usage', sub: 'requests', request: id })
  }

  const filters = filtersForRequest(route, win)
  return (
    <div className="card2">
      <Filters
        on={[route.fkey, route.fmodel, route.fprovider, route.fstatus, route.fretried].filter(Boolean).length}
        keep={
          <span className="chips" role="group" aria-label="Window">
            {WINDOWS.map((w) => (
              <button type="button" key={w} aria-pressed={w === win} onClick={() => set({ win: w })}>
                {w}
              </button>
            ))}
          </span>
        }
      >
        <FilterSelect
          label="Key"
            value={route.fkey ?? ''}
            options={withAll((keys.data ?? []).map((k) => ({ value: k.key_id, label: k.name })), route.fkey)}
            onChange={(v) => set({ fkey: v || null })}
          />
        <FilterSelect
          label="Model"
            value={route.fmodel ?? ''}
            options={withAll((models.data ?? []).map((m) => ({ value: m.id, label: m.id })), route.fmodel)}
            onChange={(v) => set({ fmodel: v || null, ftarget: null })}
          />
        <FilterSelect
          label="Provider"
            value={route.fprovider ?? ''}
            options={withAll((providers.data ?? []).map((p) => ({ value: p.provider_id, label: p.display_name })), route.fprovider)}
            onChange={(v) => set({ fprovider: v || null, ftarget: null })}
          />
        <FilterSelect<'' | 'ok' | 'failed' | '429'>
          label="Status"
            value={route.fstatus ?? ''}
            options={[
              { value: '', label: 'all' },
              { value: 'ok', label: 'ok' },
              { value: 'failed', label: 'failed' },
              { value: '429', label: 'rate limited (429)' },
            ]}
            onChange={(v) => set({ fstatus: v || null })}
          />
        <label>
          <input type="checkbox" checked={route.fretried} onChange={(e) => set({ fretried: e.target.checked })} />{' '}
          failed over only
        </label>
        <form onSubmit={submit} style={{ display: 'flex', gap: 'var(--space-4)' }}>
          <input
            type="search"
            className="mono"
            aria-label="Request id"
            placeholder="request id (r-…)"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <button type="submit" className="ghost">
            Open
          </button>
        </form>
      </Filters>
      {route.ftarget ? <div className="unit" style={{ marginTop: 'var(--space-8)' }}>
        Target: <span className="mono">{route.ftarget}</span>{' '}
        <button type="button" className="ghost" onClick={() => set({ ftarget: null })}>All targets</button>
      </div> : null}
      <RequestPages key={JSON.stringify(filters)} route={route} win={win} />
    </div>
  )
}

function RequestPages({ route, win }: { route: Route; win: string }) {
  const { backend } = useBackend()
  const [page, setPage] = useState(1)
  const q: RequestsQuery = {
    start: windowStart(win),
    key_id: route.fkey ?? undefined,
    model: route.fmodel ?? undefined,
    status: route.fstatus === '429' ? 429 : route.fstatus ?? undefined,
    target_id: route.ftarget ?? undefined,
    provider_id: route.fprovider ?? undefined,
    retried: route.fretried || undefined,
  }
  const res = useKeyedResource(
    JSON.stringify([...filtersForRequest(route, win), page]),
    (b) => b.requests({ ...q, page, page_size: PAGE_SIZE }),
    15_000,
  )
  const data = res.data
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1

  return (
    <div style={{ marginTop: 'var(--space-12)' }}>
      <h4 className="label" style={{ display: 'flex', justifyContent: 'space-between', gap: 'var(--space-8)' }}>
        <span>{data ? `${count(data.total)} ${data.total === 1 ? 'request' : 'requests'}` : 'Requests'}</span>
        <a href={backend.requestsCsvUrl(q)} download>
          CSV
        </a>
      </h4>
      {res.error ? <Verbatim text={res.error.message} size="unit" /> : null}
      {data ? (
        <>
          <RequestRows rows={data.rows} showKey />
          {pages > 1 ? (
            <div style={{ display: 'flex', gap: 'var(--space-8)', alignItems: 'center', marginTop: 'var(--space-8)' }}>
              <button type="button" className="ghost" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                Newer
              </button>
              <span className="unit">
                page {page} of {pages} · {count(data.total)} requests
              </span>
              <button type="button" className="ghost" disabled={page >= pages} onClick={() => setPage((p) => p + 1)}>
                Older
              </button>
            </div>
          ) : null}
        </>
      ) : res.loading ? (
        <div className="unit">Reading…</div>
      ) : null}
    </div>
  )
}
