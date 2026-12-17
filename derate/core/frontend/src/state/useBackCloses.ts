import { useEffect, useId, useRef } from 'react'

/** Set on the history entry a cover pushed; `navigate` replaces such an entry. */
export const onCover = (): boolean => (window.history.state as { cover?: string } | null)?.cover != null

/** Step back off a cover's entry, then do something on the one under it. The
 *  mark goes first, so the cover closing does not step back a second time. */
export function leaveCover(then: () => void): void {
  window.history.replaceState(null, '')
  window.addEventListener('popstate', then, { once: true })
  window.history.back()
}

/** On a phone Back closes what covers the screen. The cover is the same URL, so
 *  it is a history entry with nothing but a mark on it: going somewhere from
 *  inside the cover takes the entry over, and closing it any other way steps
 *  back off it, so Back never needs pressing twice. */
export function useBackCloses(active: boolean, close: () => void): void {
  const id = useId()
  const closeRef = useRef(close)
  closeRef.current = close
  const leaving = useRef(0)
  useEffect(() => {
    if (!active) return
    const mine = () => (window.history.state as { cover?: string } | null)?.cover === id
    // StrictMode runs this twice; the second run keeps the first one's entry.
    window.clearTimeout(leaving.current)
    if (!mine()) window.history.pushState({ cover: id }, '')
    const onPop = () => {
      if (!mine()) closeRef.current()
    }
    window.addEventListener('popstate', onPop)
    return () => {
      window.removeEventListener('popstate', onPop)
      leaving.current = window.setTimeout(() => {
        if (mine()) window.history.back()
      })
    }
  }, [active, id])
}
