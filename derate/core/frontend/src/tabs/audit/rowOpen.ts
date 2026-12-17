import type { HTMLAttributes, KeyboardEvent, MouseEvent } from 'react'
import { usePhone } from '../../state/usePhone'

/** How an audit row opens: a double-click or Enter, and one tap on a phone,
 *  where a double tap is the browser's zoom and the row's first cell is also a
 *  button (`When`). A link in the row stays a link. */
export function useRowOpen(title: string): (open: (() => void) | null) => HTMLAttributes<HTMLTableRowElement> {
  const phone = usePhone()
  return (open) => {
    if (!open) return {}
    return {
      tabIndex: phone ? undefined : 0,
      title: phone ? undefined : title,
      [phone ? 'onClick' : 'onDoubleClick']: (e: MouseEvent<HTMLTableRowElement>) => {
        // The row's own button, and a link in it, answer for themselves.
        if (phone && (e.target as Element).closest('a, button')) return
        // A double-click also selects the word under the pointer.
        window.getSelection()?.removeAllRanges()
        open()
      },
      onKeyDown: (e: KeyboardEvent<HTMLTableRowElement>) => {
        if (e.key === 'Enter' && e.target === e.currentTarget) open()
      },
    }
  }
}
