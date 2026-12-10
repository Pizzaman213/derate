// requires: browser coordinator -- several real tabs, one metrics stream
//
// The real-path half of `sharedStream.check.mjs`: real Chromium, real Web
// Locks and BroadcastChannel, the coordinator's real `/api/metrics/stream`.
// Five tabs used to hold five streams and leave one of the browser's six
// connections for everything else, and the Models board drew no machines (see
// the head of `sharedStream.ts`). Asserts, across one browser:
//   - N tabs hold exactly one open stream, and every tab shows live metrics;
//   - closing the tab that holds it hands it to another, still exactly one;
//   - the last tab opened still completes its `/api/cluster` read.
// Run against a coordinator serving THIS checkout's build: the bundle under
// test is whatever `$DERATE_CHECK_ORIGIN` serves.
import { chromium } from 'playwright-core'
import { ORIGIN, sessionCookie } from '../check/auth.mjs'
import { findBrowser } from '../check/browser.mjs'
import { report } from '../check/harness.mjs'

const TABS = 5
const { check, note, done } = report()

const browser = findBrowser()
if (!browser.path) {
  console.error(`no browser: ${browser.why}`)
  process.exit(1)
}
if (!sessionCookie) {
  console.error('no admin session: set DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD')
  process.exit(1)
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const engine = await chromium.launch({ executablePath: browser.path })
const context = await engine.newContext({ viewport: { width: 1280, height: 900 } })
await context.addCookies([sessionCookie])
await context.addInitScript(() => {
  window.__frames = 0
  const ch = new BroadcastChannel('derate.metrics-stream ')
  ch.onmessage = (ev) => {
    if (ev.data?.kind === 'frame') window.__frames += 1
  }
})

// Streams are counted by the browser's own request lifecycle: a stream request
// that has started and neither finished nor failed is a connection held open.
const openStreams = new Map() // request -> page
const isStream = (r) => r.url().endsWith('/api/metrics/stream')
const watch = (page) => {
  page.on('request', (r) => {
    if (isStream(r)) openStreams.set(r, page)
  })
  page.on('requestfinished', (r) => openStreams.delete(r))
  page.on('requestfailed', (r) => openStreams.delete(r))
}
const holders = () => new Set(openStreams.values())

const pages = []
for (let i = 0; i < TABS; i++) {
  const page = await context.newPage()
  watch(page)
  await page.goto(`${ORIGIN}/dashboard`, { waitUntil: 'domcontentloaded' })
  pages.push(page)
}
await sleep(6000)

check(openStreams.size === 1, `${TABS} tabs hold exactly one metrics stream (open=${openStreams.size})`)

// Every tab is fed. A second listener on the stream's channel, installed in
// each tab before the app loads, counts the frames the holder publishes -- a
// channel object hears every other object of its name, the holder tab's own
// included. The header's fault class says no tab is showing the stream stale.
const counted = await Promise.all(pages.map((p) => p.evaluate(() => window.__frames ?? -1)))
note(`frames heard per tab since it loaded: ${JSON.stringify(counted)}`)
check(counted.every((n) => n > 0), 'every tab hears the stream\'s frames')
const faults = await Promise.all(pages.map((p) => p.locator('header.stream-fault').count()))
check(faults.every((n) => n === 0), 'no tab shows the stream as stale')

// Close the holder: another tab must pick it up, and still only one.
const [holder] = holders()
if (holder) {
  const index = pages.indexOf(holder)
  await holder.close()
  // A closed page fires no requestfailed for its stream: drop it by hand.
  for (const [r, p] of openStreams) if (p === holder) openStreams.delete(r)
  pages.splice(index, 1)
  await sleep(6000)
  check(openStreams.size === 1, `after the holder tab closes, exactly one stream is open (open=${openStreams.size})`)
  check(!holders().has(holder), 'and a different tab holds it')
} else {
  check(false, 'found the tab holding the stream')
}

// The failure this exists for: a further tab still gets its cluster read
// through while the others are open.
const last = await context.newPage()
watch(last)
const clusterRead = last.waitForResponse((r) => r.url().endsWith('/api/cluster') && r.ok(), { timeout: 15000 })
  .then(() => true, () => false)
await last.goto(`${ORIGIN}/cluster`, { waitUntil: 'domcontentloaded' })
check(await clusterRead, `with ${pages.length} other tabs open, a new tab's /api/cluster read completes`)
await sleep(3000)
check(openStreams.size === 1, `and the new tab opened no stream of its own (open=${openStreams.size})`)

await engine.close()
done()
