// What counts as an error on a page, in one place.
//
// shell/screens.check.mjs (one load per screen) and uitask.mjs (a task, step
// by step) both listen to a page and sort what they hear the same way. They
// used to carry a copy each, kept in step by a comment saying so.
//
//   console   console.error. Not 'Failed to load resource': the response
//             handler judges that one, by origin.
//   uncaught  an exception nothing caught
//   http      a 4xx/5xx from `origin`, with the start of its body
//   offsite   a 4xx/5xx or a failed request to any other host (the HF
//             avatars come back 429 in bulk; somebody else's rate limiter
//             is not this UI's fault)
//   failed    a request to `origin` that never got an answer
//
// Origins are compared parsed (`new URL(u).origin`), never by string prefix:
// `http://LOCALHOST:18750` and `http://localhost:18750/` are the same origin,
// and a prefix test filed the coordinator's own 404s as offsite.

import { originOf } from './env.mjs'

export const FREEZE_CSS = '*,*::before,*::after{animation:none !important;transition:none !important}'

/** How long a 4xx/5xx body is waited for. The UI sometimes never reads one
 *  (`credentials: 'omit'` probes), and an unbounded read hung the run. */
const BODY_MS = 2000

/**
 * Listen to `page` and call `record(kind, text, request)` for each error.
 * `scrub` is applied to a response body before it is quoted.
 * @returns {{ pending: Promise<void>[], stop(): void }} `pending` settles once
 *   every 4xx/5xx body seen so far was read or given up on.
 */
export function watchPage(page, { origin, record, scrub = (t) => t }) {
  const home = originOf(origin)
  const mine = (url) => originOf(url) === home
  const pending = []

  const onConsole = (m) => {
    if (m.type() === 'error' && !m.text().startsWith('Failed to load resource')) record('console', m.text(), null)
  }
  const onPageError = (e) => record('uncaught', e.stack ?? e.message, null)
  const onResponse = (r) => {
    if (r.status() < 400) return
    const req = r.request()
    const line = `${r.status()} ${req.method()} ${r.url()}`
    if (!mine(r.url())) return record('offsite', line, req)
    const body = Promise.race([r.text(), new Promise((res) => setTimeout(() => res(null), BODY_MS))])
    pending.push(
      body.then(
        (b) => record('http', b ? `${line} -- ${scrub(b.slice(0, 300))}` : line, req),
        () => record('http', line, req),
      ),
    )
  }
  const onFailed = (req) => {
    const why = req.failure()?.errorText ?? ''
    // ERR_ABORTED is a navigation cancelling its own requests; BLOCKED_BY_CLIENT
    // is a route the caller aborted on purpose and recorded itself.
    if (why === 'net::ERR_ABORTED' || why.startsWith('net::ERR_BLOCKED_BY_CLIENT')) return
    record(mine(req.url()) ? 'failed' : 'offsite', `${req.method()} ${req.url()} -- ${why}`, req)
  }

  page.on('console', onConsole)
  page.on('pageerror', onPageError)
  page.on('response', onResponse)
  page.on('requestfailed', onFailed)
  return {
    pending,
    stop() {
      page.off('console', onConsole)
      page.off('pageerror', onPageError)
      page.off('response', onResponse)
      page.off('requestfailed', onFailed)
    },
  }
}
