import type { CSSProperties, MouseEvent } from 'react'
import type { AuditEntry } from '../../api/types'
import { Icon } from '../../components/Icon'
import { plainClick, useRouter } from '../../state/router'
import { ABSENT, changeText, diffEntry, targetDest } from './diff'
import { StackTable } from '../../components/StackTable'
import { PhoneNote } from '../../components/PhoneNote'
import { usePhone } from '../../state/usePhone'
import { useRowOpen } from './rowOpen'

// The pieces the log and the actor view share: the one-line table, the
// target link, the pager. Kept out of AuditTab.tsx so ActorPanel.tsx does not
// import the screen that imports it.

/** A cell value that would widen its row past one line is cut with an
 *  ellipsis; the whole value is in its `title`. */
function clip(maxWidth: string): CSSProperties {
  return {
    display: 'inline-block',
    maxWidth,
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    verticalAlign: 'bottom',
  }
}

const NOWRAP: CSSProperties = { whiteSpace: 'nowrap' }

/** A row that opens something shows a pointer. The row whose event the
 *  actor view is showing is lifted to the panel (the card is recessed) and
 *  marked down its left edge in the selection colour. */
export function rowStyle(clickable: boolean, selected: boolean): CSSProperties | undefined {
  if (!clickable && !selected) return undefined
  return {
    ...(clickable ? { cursor: 'pointer' } : null),
    ...(selected ? { background: 'var(--panel)', boxShadow: 'inset 2px 0 0 var(--select-on-panel)' } : null),
  }
}

/** The audit rows, one line each. A row's changes are summarised to the first
 *  one plus a count; the full list is the cell's tooltip and the actor view's
 *  "This event". Double-click or Enter on a row opens that row's actor --
 *  unless the row has no actor, which would otherwise query every actor. */
export function AuditTable({
  entries,
  onOpen,
  showActor = true,
  selectedId,
}: {
  entries: AuditEntry[]
  onOpen?: (e: AuditEntry) => void
  showActor?: boolean
  selectedId?: number
}) {
  const rowOpen = useRowOpen('Double-click for the actor breakdown')
  return (
    <div style={{ overflowX: 'auto' }}>
      <PhoneNote text={onOpen && 'Tap an event for who did it and what else they did.'} />
      <StackTable>
        <thead>
          <tr>
            <th scope="col">When</th>
            {showActor ? <th scope="col">Actor</th> : null}
            <th scope="col">Action</th>
            <th scope="col">Target</th>
            <th scope="col">IP</th>
            <th scope="col">Changes</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((e) => {
            const [first, ...rest] = diffEntry(e.before, e.after)
            return (
              <tr
                key={e.id}
                style={rowStyle(Boolean(onOpen && e.actor), e.id === selectedId)}
                aria-selected={e.id === selectedId || undefined}
                {...rowOpen(onOpen && e.actor ? () => onOpen(e) : null)}
              >
                <td className="mono" style={NOWRAP}>
                  <When ts={e.ts} onOpen={onOpen && e.actor ? () => onOpen(e) : undefined} />
                </td>
                {showActor ? <td style={NOWRAP}>{e.actor || ABSENT}</td> : null}
                <td className="mono" style={NOWRAP}>
                  {e.action}
                </td>
                <td style={NOWRAP}>
                  <TargetCell kind={e.target_kind} id={e.target_id} />
                </td>
                <td className="mono" style={NOWRAP}>
                  {e.ip ?? ABSENT}
                </td>
                <td style={NOWRAP} title={first ? [first, ...rest].map(changeText).join('\n') : undefined}>
                  {first ? (
                    <>
                      {/* Only the first change is clipped: the count of the
                          rest is what says the row has more to read. */}
                      <span className="mono" style={clip('32ch')}>
                        {changeText(first)}
                      </span>
                      {rest.length > 0 ? <span className="unit"> (+{rest.length} more)</span> : null}
                    </>
                  ) : (
                    <span className="unit">{ABSENT}</span>
                  )}
                </td>
              </tr>
            )
          })}
        </tbody>
      </StackTable>
    </div>
  )
}

/** When it happened, and on a phone the button that opens the event: a whole
 *  row that answers to a tap does not tell a screen reader so. */
export function When({ ts, onOpen }: { ts: number; onOpen?: () => void }) {
  const phone = usePhone()
  const at = new Date(ts * 1000)
  const time = <time dateTime={at.toISOString()}>{at.toLocaleString()}</time>
  if (!phone || !onOpen) return time
  return (
    <button type="button" className="whenopen" onClick={onOpen}>
      {time}
    </button>
  )
}

export function TargetCell({ kind, id }: { kind: string; id: string }) {
  const { linkTo, navigate } = useRouter()
  const phone = usePhone()
  const dest = targetDest(kind, id)
  return (
    <span>
      <span className="unit">{kind || ABSENT}</span>{' '}
      {dest ? (
        <a
          className="mono"
          href={linkTo(dest)}
          title={id}
          style={phone ? undefined : clip('24ch')}
          onClick={(ev: MouseEvent<HTMLAnchorElement>) => {
            if (!plainClick(ev)) return
            ev.preventDefault()
            navigate(dest)
          }}
        >
          {id}
        </a>
      ) : (
        <span className="mono" title={id || undefined} style={phone ? undefined : clip('24ch')}>
          {id || ABSENT}
        </span>
      )}
    </span>
  )
}

/** "Page X of Y · N entries" and Newer/Older. `noun` is singular, plural. */
export function Pager({
  page,
  pages,
  total,
  noun,
  onPage,
}: {
  page: number
  pages: number
  total: number
  noun: readonly [string, string]
  onPage: (page: number) => void
}) {
  return (
    <div
      style={{
        display: 'flex',
        gap: 'var(--space-10)',
        alignItems: 'center',
        justifyContent: 'flex-end',
        marginTop: 'var(--space-10)',
      }}
    >
      <span className="unit">
        Page <span className="mono">{page}</span> of <span className="mono">{pages}</span>
        {' · '}
        <span className="mono">{total}</span> {total === 1 ? noun[0] : noun[1]}
      </span>
      <button type="button" disabled={page <= 1} onClick={() => onPage(page - 1)}>
        <Icon name="chevron-left" size={14} decorative />
        Newer
      </button>
      <button type="button" disabled={page >= pages} onClick={() => onPage(page + 1)}>
        Older
        <Icon name="chevron-right" size={14} decorative />
      </button>
    </div>
  )
}
