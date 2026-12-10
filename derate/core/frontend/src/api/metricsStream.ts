import type { StreamState } from './client'
import { apiUrl } from './origin'
import { scrub } from './redact'
import type { OpenStream } from './sharedStream'
import type { MetricsFrame } from './types'

/** One `EventSource` on the metrics stream, reconnecting with backoff. Only
 *  `shareStream` calls this: every tab going through it is what keeps a
 *  browser to one stream connection however many tabs are open. */
export const openMetricsStream: OpenStream<MetricsFrame, StreamState> = (onFrame, onState) => {
  let es: EventSource | null = null
  let timer: number | undefined
  let attempt = 0
  let closed = false
  let staleSince = 0

  // 1s, 2s, 4s ... capped at 30s. A coordinator restart should be picked up
  // quickly; a coordinator that is gone should not be hammered.
  const backoffMs = () => Math.min(30_000, 1000 * 2 ** Math.min(attempt, 5))

  const connect = () => {
    if (closed) return
    if (attempt === 0) onState({ status: 'connecting' })
    es = new EventSource(apiUrl('/api/metrics/stream'))

    es.onopen = () => {
      attempt = 0
      staleSince = 0
      onState({ status: 'open' })
    }

    es.onmessage = (ev) => {
      try {
        onFrame(scrub(JSON.parse(ev.data) as MetricsFrame))
      } catch {
        // A malformed frame is not a disconnect. Drop it, keep the stream.
      }
    }

    es.onerror = () => {
      es?.close()
      es = null
      if (closed) return
      if (!staleSince) staleSince = Date.now()
      const wait = backoffMs()
      attempt += 1
      onState({ status: 'stale', since: staleSince, retryInMs: wait, attempt })
      timer = window.setTimeout(connect, wait)
    }
  }

  connect()
  return () => {
    closed = true
    es?.close()
    if (timer) window.clearTimeout(timer)
  }
}
