import { usePhone } from '../state/usePhone'
import { Icon } from './Icon'

/** The way out of a full-screen sheet or dialog on a phone: back, and what this
 *  is, held at the top while the content scrolls under it. Draws nothing on a
 *  wider screen, where a sheet is a card with its own Close; those buttons
 *  carry `sheet-close` and are hidden on a phone, so there is one way out and
 *  it never moves. */
export function SheetBar({ title, onClose, disabled }: { title: string; onClose(): void; disabled?: boolean }) {
  if (!usePhone()) return null
  return (
    <div className="sheetbar">
      <button type="button" className="ghost" aria-label="Close" onClick={onClose} disabled={disabled}>
        <Icon name="chevron-left" size={20} decorative />
      </button>
      {/* The sheet names itself to assistive technology already. */}
      <span aria-hidden="true">{title}</span>
    </div>
  )
}
