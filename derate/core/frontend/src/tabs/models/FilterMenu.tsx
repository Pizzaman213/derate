import { useCallback, useEffect, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { Icon } from '../../components/Icon'
import { useDismiss } from '../../components/useDismiss'
import { usePhone } from '../../state/usePhone'
import { joinBar, splitBar, toggleFilter } from './query'
import type { FilterMenuSection } from './query'

/** The Filters menu: one column per question, lined up by the grid they share.
 *
 *  Each choice toggles its token in the query, which stays the one place a
 *  filter lives, so the chips, the box and this menu cannot disagree. It stays
 *  open across picks, because filters combine. */
export function FilterMenu({
  query,
  onQuery,
  active,
  menu,
  shownCount,
}: {
  query: string
  onQuery(q: string): void
  /** How many filters are on. */
  active: number
  menu(): FilterMenuSection[]
  shownCount: number
}) {
  const [open, setOpen] = useState(false)
  const phone = usePhone()
  const wrap = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const close = useCallback(() => setOpen(false), [])
  const dismiss = useDismiss(open, close, wrap, button, phone)
  const items = () => [
    ...(panel.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemcheckbox"]') ?? []),
  ]

  useEffect(() => {
    if (open) (items()[0] ?? panel.current)?.focus()
  }, [open])
  // Unticking a choice that now shows nothing takes its row away, and the
  // focus with it. Keep the keyboard in the menu.
  useEffect(() => {
    if (open && document.activeElement === document.body) panel.current?.focus()
  })

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    dismiss.onKeyDown(e)
    if (!open || (e.key !== 'ArrowDown' && e.key !== 'ArrowUp')) return
    e.preventDefault()
    const list = items()
    const at = list.indexOf(document.activeElement as HTMLButtonElement)
    const next = e.key === 'ArrowDown' ? (at + 1) % list.length : at <= 0 ? list.length - 1 : at - 1
    list[next]?.focus()
  }

  const sections = open ? menu() : []
  return (
    <div ref={wrap} className="mdl-fmenu" onKeyDown={onKeyDown} onBlur={dismiss.onBlur}>
      <button
        ref={button}
        type="button"
        className="mdl-search-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        Filters
        {active ? <span className="mdl-badge">{active}</span> : null}
        <Icon name={phone && open ? 'chevron-up' : 'chevron-down'} size={12} decorative />
      </button>
      {open ? (
        // Focusable, so a press on the space between choices stays inside.
        <div ref={panel} className="mdl-bar-panel mdl-fmenu-panel" tabIndex={-1}>
          <div role="menu" aria-label="Filters" className="mdl-fmenu-groups">
            {sections.map((s) => (
              <div key={s.title} role="group" aria-label={`${s.title}, ${s.note}`} className="mdl-fmenu-group">
                <div className="mdl-fmenu-title">{s.title}</div>
                <div className="mdl-fmenu-note">{s.note}</div>
                <div className="mdl-fmenu-items">
                  {s.choices.map((c) => (
                    <button
                      key={c.token}
                      type="button"
                      role="menuitemcheckbox"
                      aria-checked={c.on}
                      title={c.token}
                      className="mdl-fmenu-item"
                      onClick={() => onQuery(toggleFilter(query, c.token))}
                    >
                      <span className="mdl-fmenu-check" aria-hidden="true">
                        {c.on ? <Icon name="check" size={12} decorative /> : null}
                      </span>
                      <span className="mdl-fmenu-label">{c.label}</span>
                      <span className="mdl-fmenu-count">{c.count.toLocaleString()}</span>
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>
          <div className="mdl-fmenu-foot">
            <span role="status">{shownCount.toLocaleString()} {shownCount === 1 ? 'model' : 'models'}</span>
            <span>You can also type filters in the bar, like quant:bf16</span>
            {active ? (
              <button
                type="button"
                className="mdl-search-btn"
                onClick={() => onQuery(joinBar([], splitBar(`${query} `).text.trimEnd()))}
              >
                Clear all
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  )
}
