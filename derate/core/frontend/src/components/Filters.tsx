import { useState, type ReactNode } from 'react'
import { usePhone } from '../state/usePhone'
import { Icon } from './Icon'
import { Select, type SelectOption } from './Select'

/** A list's filter row. On a phone the fields fold behind one button that says
 *  how many are on, so the list itself starts near the top of the screen;
 *  `keep` (the time window, a New button) stays in view beside it. */
export function Filters({ on, keep, children }: { on: number; keep?: ReactNode; children: ReactNode }) {
  const phone = usePhone()
  const [open, setOpen] = useState(false)
  if (!phone) {
    return (
      <div className="filters">
        {children}
        {keep ? <span className="filters-keep">{keep}</span> : null}
      </div>
    )
  }
  return (
    <div className="filters">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
        Filters{on ? ` · ${on} on` : ''} <Icon name={open ? 'chevron-up' : 'chevron-down'} size={14} decorative />
      </button>
      {keep ? <span className="filters-keep">{keep}</span> : null}
      {open ? <div className="filters-fields">{children}</div> : null}
    </div>
  )
}

/** One choice in a filter row, with its name beside it. A span and not a
 *  `<label>`: a label's own click would reopen the list just dismissed. */
export function FilterSelect<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: T
  options: readonly SelectOption<T>[]
  onChange(v: T): void
}) {
  return (
    <span className="filter">
      {label}
      <Select aria-label={label} value={value} options={options} onChange={onChange} />
    </span>
  )
}
