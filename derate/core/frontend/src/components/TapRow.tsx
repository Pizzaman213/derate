import type { MouseEvent, ReactNode } from 'react'
import { Icon, type IconName } from './Icon'
import { Lamp } from './Lamp'

export interface TapRowProps {
  title: ReactNode
  /** The line under the title. */
  sub?: ReactNode
  icon?: IconName
  signal?: { value: 'live' | 'warn' | 'fault' | 'idle'; label: string }
  /** A figure at the right, before the chevron. */
  value?: ReactNode
  /** A real URL, when the row goes to one; otherwise the row is a button. */
  href?: string
  current?: boolean
  onClick(e: MouseEvent): void
}

/** What a tap row says: shared by the row itself and by a `<summary>` that
 *  opens in place. */
export function TapRowBody({ title, sub, icon, signal, value, chevron = 'chevron-right' }: Omit<TapRowProps, 'onClick'> & { chevron?: IconName | null }) {
  return (
    <>
      {signal ? <Lamp signal={signal.value} label={signal.label} /> : null}
      {icon ? <Icon name={icon} size={20} decorative /> : null}
      <span className="taprow-text">
        <span className="label">{title}</span>
        {sub ? <span className="unit">{sub}</span> : null}
      </span>
      {value != null ? <span className="unit mono">{value}</span> : null}
      {chevron ? <Icon name={chevron} size={16} decorative /> : null}
    </>
  )
}

/** One full-width row of a `.taplist`: a name, a line about it, and the whole
 *  row as the target. Replaces the double-click a desktop list opens on. */
export function TapRow({ href, current, onClick, ...body }: TapRowProps) {
  return href ? (
    <a className="taprow" href={href} aria-current={current ? 'page' : undefined} onClick={onClick}>
      <TapRowBody {...body} />
    </a>
  ) : (
    <button type="button" className="taprow" onClick={onClick}>
      <TapRowBody {...body} />
    </button>
  )
}
