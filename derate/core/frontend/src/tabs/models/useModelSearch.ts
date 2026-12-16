import { useCallback, useEffect, useRef, useState } from 'react'
import { useRouter } from '../../state/router'
import { asBar, withRecent } from './query'

const RECENT_KEY = 'derate.models.recent'

function storedRecents(): string[] {
  try {
    const list: unknown = JSON.parse(window.localStorage.getItem(RECENT_KEY) ?? '[]')
    return Array.isArray(list) ? list.filter((q): q is string => typeof q === 'string').slice(0, 5) : []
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

  // Replaced, so typing is not a trail of Back steps, and once typing pauses,
  // because a browser limits how often a page may write its address.
  useEffect(() => {
    const q = query.trim() || null
    if (q === agreed.current) return
    const id = window.setTimeout(() => {
      agreed.current = q
      navigate({ q }, { replace: true })
    }, 250)
    return () => window.clearTimeout(id)
  }, [query, navigate])

  const remember = useCallback(
    (q: string) =>
      setRecent((prev) => {
        const next = withRecent(prev, q)
        try {
          window.localStorage.setItem(RECENT_KEY, JSON.stringify(next))
        } catch {
          // Private mode or a full store: the list still works for this visit.
        }
        return next
      }),
    [],
  )

  return { query, setQuery, recent, remember }
}
