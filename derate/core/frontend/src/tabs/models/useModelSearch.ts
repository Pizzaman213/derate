import { useCallback, useEffect, useRef, useState } from 'react'
import { useRouter } from '../../state/router'
import { asBar, linkIn } from './query'
import { mayKeep, RECENTS, withRecent } from './suggest'

const RECENT_KEY = 'derate.models.recent'

function storedRecents(): string[] {
  try {
    const list: unknown = JSON.parse(window.localStorage.getItem(RECENT_KEY) ?? '[]')
    if (!Array.isArray(list)) return []
    const kept = list.filter((q): q is string => typeof q === 'string' && mayKeep(q)).slice(0, RECENTS)
    // An older build may have saved a key here: erase it, not only hide it.
    if (kept.length < list.length) window.localStorage.setItem(RECENT_KEY, JSON.stringify(kept))
    return kept
  } catch {
    return []
  }
}

/** The models list's query: held here while it is typed, kept in `?q=` so it
 *  survives a reload and can be sent to somebody, and remembered once it has
 *  been used. */
export function useModelSearch() {
  const { route, navigate } = useRouter()
  const [query, setQuery] = useState(() => asBar(route.q))
  const [recent, setRecent] = useState(storedRecents)

  // The last value of `?q=` this box and the URL agreed on. Anything else in
  // the URL came from outside (Back, a link), and then the URL wins.
  const agreed = useRef(route.q)
  useEffect(() => {
    if (route.q === agreed.current) return
    agreed.current = route.q
    setQuery(asBar(route.q))
  }, [route.q])

  const keep = useCallback(
    (text: string) => {
      // A link opens one model; it is not a search to come back to. A key is
      // never written down.
      const q = (linkIn(text) || !mayKeep(text) ? '' : text.trim()) || null
      if (q === agreed.current) return
      agreed.current = q
      navigate({ q }, { replace: true })
    },
    [navigate],
  )

  // Replaced, so typing is not a trail of Back steps, and once typing pauses,
  // because a browser limits how often a page may write its address.
  useEffect(() => {
    const id = window.setTimeout(() => keep(query), 250)
    return () => window.clearTimeout(id)
  }, [query, keep])

  const remember = useCallback(
    (q: string) => {
      // Now, not when typing pauses: opening a model adds a history entry, and
      // a write after that lands on the model, so Back came to an empty bar.
      keep(q)
      if (!mayKeep(q)) return
      setRecent((prev) => {
        const next = withRecent(prev, q)
        try {
          window.localStorage.setItem(RECENT_KEY, JSON.stringify(next))
        } catch {
          // Private mode or a full store: the list still works for this visit.
        }
        return next
      })
    },
    [keep],
  )

  return { query, setQuery, recent, remember }
}
