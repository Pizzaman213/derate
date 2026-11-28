import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react'

// Which node or link the pointer is over, in the sidebar OR the graph.
//
// Deliberately not in the URL and not in `selection.tsx`: selection is
// something you send to somebody, hover is where your mouse happens to be.
// Writing it to the address bar would put a history entry (or at best a
// replace) behind every mouse move. One value, either kind -- hovering a
// node clears a hovered link, because the pointer is only ever over one thing.

export type Hover = { kind: 'node'; id: string } | { kind: 'link'; key: string } | null

export interface HoverApi {
  hover: Hover
  hoverNode: string | null
  hoverLink: string | null
  setHoverNode: (id: string | null) => void
  setHoverLink: (key: string | null) => void
}

const Ctx = createContext<HoverApi | null>(null)

export function HoverProvider({ children }: { children: ReactNode }) {
  const [hover, setHover] = useState<Hover>(null)

  // Leaving only clears what that surface set: moving from one row straight to
  // the next fires leave(A) after enter(B) in some browsers, and an
  // unconditional clear would erase B.
  const setHoverNode = useCallback((id: string | null) => {
    setHover((cur) => {
      if (id != null) return { kind: 'node', id }
      return cur?.kind === 'node' ? null : cur
    })
  }, [])
  const setHoverLink = useCallback((key: string | null) => {
    setHover((cur) => {
      if (key != null) return { kind: 'link', key }
      return cur?.kind === 'link' ? null : cur
    })
  }, [])

  const value = useMemo<HoverApi>(
    () => ({
      hover,
      hoverNode: hover?.kind === 'node' ? hover.id : null,
      hoverLink: hover?.kind === 'link' ? hover.key : null,
      setHoverNode,
      setHoverLink,
    }),
    [hover, setHoverNode, setHoverLink],
  )
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

const NONE: HoverApi = {
  hover: null,
  hoverNode: null,
  hoverLink: null,
  setHoverNode: () => {},
  setHoverLink: () => {},
}

/** Outside a provider this is inert rather than a throw: hover is decoration,
 *  and a surface mounted without it (a check, a story) must still render. */
export function useHover(): HoverApi {
  return useContext(Ctx) ?? NONE
}
