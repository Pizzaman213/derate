import { createContext, useContext, useMemo, useState, type ReactNode } from 'react'
import type { HistoryWindow } from '../state/history'

// The sidebar's time window: `live` (the 60 s ring) or an archive window.
// Shared by the roster and the node detail so two cards never disagree about
// which moment they describe. It is the SIDEBAR's window -- the graph has no
// time axis to scrub, so there is nothing for it to follow.
interface Api {
  window: HistoryWindow
  setWindow: (w: HistoryWindow) => void
}
const Ctx = createContext<Api>({ window: 'live', setWindow: () => {} })

export function SidebarWindowProvider({ children }: { children: ReactNode }) {
  const [window, setWindow] = useState<HistoryWindow>('live')
  const value = useMemo(() => ({ window, setWindow }), [window])
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export const useSidebarWindow = () => useContext(Ctx)
