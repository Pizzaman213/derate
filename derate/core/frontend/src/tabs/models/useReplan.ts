import { useCallback, useEffect, useRef, useState } from 'react'
import type { PlanRequest, PlanResponse } from '../../api/types'
import type { BoardRow } from './board'
import { askIn, freeNow, settled } from './memoryDrift'

/** Taking the same plan again, because the machine moved and not the request. */
export function useReplan(planBody: PlanRequest) {
  const [again, setAgain] = useState(0)
  // Stamped with the request it was about, so a change of any knob ends it.
  const [resizedFor, setResizedFor] = useState<PlanRequest | null>(null)
  const replan = useCallback(() => setAgain((n) => n + 1), [])
  return {
    /** For the plan effect's dependencies. */
    again,
    replan,
    /** A launch was refused for memory that has since gone. The new verdict
     *  brings its own override, or a size that fits. */
    refused: () => {
      setResizedFor(planBody)
      replan()
      return true
    },
    launching: () => setResizedFor(null),
    resized: resizedFor === planBody,
  }
}

/** Re-plan when free memory on the planned machines has moved away from what
 *  the verdict was judged on. Adds no polling: `rows` carries the memory
 *  report the page already reads. Paused while a launch is being sent, while
 *  an answer is on its way, and while the model runs (nothing is planned). */
export function useMemoryDrift(p: {
  result: PlanResponse | null
  rows: BoardRow[]
  paused: boolean
  replan: () => void
}) {
  const { result, paused, replan } = p
  const planned = p.rows.filter((r) => r.inPlan)
  const free = planned.some((r) => r.stale) ? null : freeNow(planned)
  const askedAt = useRef<number | null>(null)
  useEffect(() => {
    if (settled(result, free)) askedAt.current = null
    const wait = paused ? null : askIn(result, free, askedAt.current, Date.now())
    if (wait == null) return
    const timer = window.setTimeout(() => {
      askedAt.current = Date.now()
      replan()
    }, wait)
    return () => window.clearTimeout(timer)
  }, [paused, result, free, replan])
}
