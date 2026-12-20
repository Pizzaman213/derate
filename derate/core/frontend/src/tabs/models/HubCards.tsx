import type { ModelKind } from '../../api/types'
import type { ReactNode } from 'react'
import type { HubSource } from './useModelList'
import { Lamp } from '../../components/Lamp'
import { KINDS, kindLabel } from './kinds'
import { OwnerMark, useAvatars } from './OwnerMark'
import { ownerOf, repoOf } from './owner'
import { describeQuery, parseQuery } from './query'
import { band, fitsNow } from './rows'
import type { ModelRow } from './rows'
import { bandWord, formatParams } from './verdictView'

export interface HubCardsProps {
  rows: ModelRow[]
  query: string
  /** How many Hugging Face sent, before this page narrowed them. */
  listed: number
  /** Listed models with no verdict, which "only what fits" cannot show. */
  unchecked: ModelRow[]
  /** The box holds a key, so nothing was asked. */
  holdsKey: boolean
  /** Why Hugging Face could not answer, in its own words. */
  failure: string | null
  selectedId: string | null
  onOpen(row: ModelRow): void
  loading: boolean
  /** What to change when nothing matched. */
  ways: ReactNode
  onlyFits: boolean
  onOnlyFits(v: boolean): void
  source: HubSource
  onSource(v: HubSource): void
  kind: ModelKind | 'all'
  onKind(v: ModelKind | 'all'): void
}

/** Only the words are asked of Hugging Face. Everything else narrows the page it
 *  sent, so with a page in hand that is what came up empty. */
function hubNote(query: string, listed: number, kind: ModelKind | 'all', onlyFits: boolean): string {
  if (!listed)
    return query.trim()
      ? `Nothing on Hugging Face matches ${describeQuery(query)}.`
      : 'Hugging Face sent nothing for this source and kind.'
  const asked = [
    kind === 'all' ? '' : kindLabel(kind),
    onlyFits ? 'what fits this cluster' : '',
    describeQuery(query),
  ].filter(Boolean)
  return `None of the ${listed} models listed from Hugging Face match ${asked.join(' and ')}.`
}

/** The hub view: cards to browse, because a search across the hub is
 *  browsing, and a card has room for the facts people choose by there --
 *  who published it, what kind it is, how many pulled it. The verdict still
 *  sits on every card, read off the same row the list draws. */
export function HubCards({
  rows,
  query,
  listed,
  unchecked,
  holdsKey,
  failure,
  selectedId,
  onOpen,
  loading,
  ways,
  onlyFits,
  onOnlyFits,
  source,
  onSource,
  kind,
  onKind,
}: HubCardsProps) {
  useAvatars()

  const hidden = unchecked.filter((r) => !fitsNow(r))
  const needsVerdict = onlyFits || parseQuery(query).filters.some((f) => f.key === 'fits')
  return (
    <div className="mdl-hub">
      <div className="mdl-hub-filters">
        <div className="chips mdl-chips" role="group" aria-label="Source">
          {(
            [
              ['original', 'Original repos'],
              ['unsloth', 'Unsloth quants'],
            ] as const
          ).map(([id, label]) => (
            <button key={id} type="button" aria-pressed={source === id} onClick={() => onSource(id)}>
              {id === 'unsloth' ? <OwnerMark owner="unsloth" variant="inline" /> : null}
              {label}
            </button>
          ))}
        </div>
        <span className="unit">
          {source === 'unsloth'
            ? 'GGUF and dynamic 4-bit copies from unsloth'
            : 'Repos from the publishers themselves'}
        </span>
        <div className="chips mdl-chips" role="group" aria-label="Kind of model">
          {[{ id: 'all' as const, label: 'All' }, ...KINDS].map((k) => (
            <button
              key={k.id}
              type="button"
              aria-pressed={kind === k.id}
              onClick={() => onKind(k.id)}
            >
              {k.label}
            </button>
          ))}
        </div>
        <label className="mdl-check unit">
          <input type="checkbox" checked={onlyFits} onChange={(e) => onOnlyFits(e.target.checked)} />
          Only what fits this cluster
          {onlyFits && hidden.length ? ` (${hidden.length} not judged)` : ''}
        </label>
      </div>

      {rows.length ? (
        <div className="mdl-hub-grid">
          {rows.map((row) => {
            const owner = ownerOf(row.model_id)
            const word = bandWord(band(row), row.checking, row.reason != null)
            const params = formatParams(row.total_params)
            return (
              <button
                key={row.key}
                type="button"
                className="mdl-hub-card"
                aria-current={row.model_id === selectedId ? 'true' : undefined}
                onClick={() => onOpen(row)}
              >
                <span className="mdl-hub-card-head">
                  <OwnerMark owner={owner} variant="card" />
                  <span className="mdl-hub-card-name">
                    <span className="mdl-hub-card-repo mdl-ellipsis">{repoOf(row.model_id)}</span>
                    {owner ? <span className="unit mdl-ellipsis">{owner}</span> : null}
                  </span>
                </span>
                <span className="mdl-pills">
                  <span className="mdl-pill">{kindLabel(row.kind)}</span>
                  {params ? <span className="mdl-pill">{params}</span> : null}
                </span>
                <span className="unit mono">
                  {row.downloads?.toLocaleString() ?? '—'} dl · {row.likes?.toLocaleString() ?? '—'}{' '}
                  likes
                  {row.lastModified ? ` · updated ${new Date(row.lastModified).toLocaleDateString()}` : null}
                </span>
                <span className="mdl-hub-card-foot">
                  <span className="mdl-hub-card-verdict">
                    <Lamp signal={word.signal} hollow={word.signal === 'idle'} label={word.label} />
                    <span className="unit">{word.label}</span>
                  </span>
                  {row.dtype ? <span className="unit mono">{row.dtype}</span> : null}
                </span>
              </button>
            )
          })}
        </div>
      ) : (
        <div>
          <p className="unit">
            {holdsKey
              ? 'That looks like a key, so it was not sent to Hugging Face or saved.'
              : failure
              ? `Hugging Face could not be read: ${failure}`
              : loading
              ? 'Asking Hugging Face…'
              : needsVerdict && hidden.some((r) => r.checking)
                ? 'Checking which of these fit…'
                : needsVerdict && hidden.length
                  ? `None of these is known to fit this cluster: ${hidden.length} not judged.`
                  : hubNote(query, listed, kind, onlyFits)}
          </p>
          {loading ? null : ways}
        </div>
      )}
    </div>
  )
}
