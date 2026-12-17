import type { CSSProperties } from 'react'
import { usePhone } from '../state/usePhone'
import { Select } from './Select'

/** As many tabs as fit across a 360px phone with a label each. */
const PHONE_TABS = 4

/** A screen's sections: the `.subs` tab bar, or one picker on a phone when
 *  there are more sections than fit across it.
 *
 *  `idPrefix` names the pair `<prefix>-tab-<id>` / `<prefix>-<id>`, for a bar
 *  whose panels point back at it. The picker takes the current tab's id, so the
 *  panel on screen keeps its label either way. */
export function SubTabs<T extends string>({
  label,
  tabs,
  value,
  onPick,
  idPrefix,
  style,
}: {
  label: string
  tabs: readonly { id: T; label: string }[]
  value: T
  onPick(id: NoInfer<T>): void
  idPrefix?: string
  style?: CSSProperties
}) {
  const phone = usePhone()
  const tabId = (id: T) => (idPrefix ? `${idPrefix}-tab-${id}` : undefined)

  if (phone && tabs.length > PHONE_TABS) {
    return (
      <Select
        id={tabId(value)}
        aria-label={label}
        className="subspick"
        value={value}
        options={tabs.map((t) => ({ value: t.id, label: t.label }))}
        onChange={onPick}
      />
    )
  }
  return (
    <div className="subs" role="tablist" aria-label={label} style={style}>
      {tabs.map((t) => (
        <button
          type="button"
          key={t.id}
          id={tabId(t.id)}
          role="tab"
          aria-selected={value === t.id}
          aria-controls={idPrefix ? `${idPrefix}-${t.id}` : undefined}
          onClick={() => onPick(t.id)}
        >
          {t.label}
        </button>
      ))}
    </div>
  )
}
