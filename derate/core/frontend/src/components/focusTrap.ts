import { useEffect, useRef, type RefObject } from 'react'

// Tab containment for every modal. One copy, because the boundary rules below were
// found by getting them wrong once, and a second spelling would get them wrong
// again independently.

export const FOCUSABLE =
  'a[href],button:not([disabled]),textarea:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])'

export function focusables(card: HTMLElement | null): HTMLElement[] {
  return card ? Array.from(card.querySelectorAll<HTMLElement>(FOCUSABLE)) : []
}

/** Keeps a Tab keydown inside `card`. Returns without touching the event for
 *  any other key. */
export function containTab(e: KeyboardEvent, card: HTMLElement | null): void {
  if (e.key !== 'Tab') return
  const items = focusables(card)
  if (items.length === 0) {
    e.preventDefault()
    card?.focus()
    return
  }
  const first = items[0]!
  const last = items[items.length - 1]!
  const active = document.activeElement
  // Full containment, not just the two ends: if focus is anywhere outside
  // the card at all -- it escaped via a removed element handing focus
  // back to <body>, a stray portal, anything -- Tab snaps it back inside
  // instead of only catching the boundary case. The card itself is also
  // a valid Shift+Tab boundary: it's focusable (tabIndex={-1}, focused
  // by a click on its own padding, or as the fallback target when the
  // card has no focusable children at all), and `card.contains(card)`
  // is true for it, so without this clause `atBoundary` would be false
  // and a Shift+Tab from the card would fall through to the browser's
  // default -- moving focus to whatever is previous in document order
  // outside the portal, since the card lives under document.body.
  const inside = active != null && card != null && card.contains(active)
  const atBoundary = e.shiftKey ? active === first || active === card : active === last
  if (!inside || atBoundary) {
    e.preventDefault()
    ;(e.shiftKey ? last : first).focus()
  }
}

/** What an open modal does with the keyboard: focus moves to the card once, on
 *  open, Tab stays inside it, Escape calls `onEscape` when there is one, and on
 *  close focus goes back to what opened it unless something else took it.
 *  Read through a ref so a re-render -- a poll landing, a parent passing a new
 *  closure -- never re-runs the effect: it used to, and every re-run took focus
 *  out of the field being typed in. */
export function useModalKeys(card: RefObject<HTMLElement>, active: boolean, onEscape: (() => void) | null): void {
  const escape = useRef(onEscape)
  const opener = useRef<HTMLElement | null>(null)
  escape.current = onEscape
  useEffect(() => {
    if (!active) return
    const el = card.current
    // Turning the phone can make a page a modal and back with somebody typing
    // in it: focus already inside stays there, and the opener stays the opener.
    if (!el?.contains(document.activeElement)) {
      opener.current = document.activeElement as HTMLElement | null
      el?.focus()
    }
    const onKeyDown = (e: KeyboardEvent) => {
      // A dialog opened over this one owns the keyboard until it closes.
      const top = document.activeElement?.closest('[role="dialog"]')
      if (top && top !== el) return
      if (escape.current && e.key === 'Escape') escape.current()
      else containTab(e, el)
    }
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      // Still on the page: it stopped being a modal, nothing closed.
      if (el?.isConnected) return
      const now = document.activeElement
      if (!now || now === document.body) opener.current?.focus({ preventScroll: true })
    }
  }, [active, card])
}
