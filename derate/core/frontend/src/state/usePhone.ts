import { useSyncExternalStore } from 'react'
import { breakpoints } from '../../../../../.omp/design/tokens/tokens.ts'

// The one width at which derate is drawn for a phone: the pack's `sm`
// breakpoint, the same 760px every phone rule in styles/phone.css uses.
const query = window.matchMedia(`(max-width: ${breakpoints.sm}px)`)

const subscribe = (changed: () => void) => {
  query.addEventListener('change', changed)
  return () => query.removeEventListener('change', changed)
}

/** Whether this is a phone-width screen. Only for where the MARKUP differs (a
 *  tab bar that becomes a picker, a sidebar that becomes a sheet); anything CSS
 *  can say belongs in styles/phone.css. */
export function usePhone(): boolean {
  return useSyncExternalStore(subscribe, () => query.matches)
}
