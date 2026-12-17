// requires: browser coordinator python -- it opens the real screens in a real browser
//
// The first verifier in this repo that looks at a screen.
//
// Every other *.check.mjs checks a pure function: the URL scheme, the graph
// layout, the quantization ladder, the QR encoder. That is the right shape for
// most of what can go wrong, and it leaves one whole class untouched -- the app
// can pass the entire suite AND a green typecheck and still render a blank
// page, because "it mounted" is not a type and nothing here had ever loaded
// the bundle.
//
//   node src/shell/screens.check.mjs                 assert, and capture
//   node src/shell/screens.check.mjs --capture-only  capture only
//   DERATE_CHECK_ORIGIN=http://localhost:18088 node src/shell/screens.check.mjs
//
// It writes derate/core/frontend/screens/<dest>.png -- one per destination in state/routes.ts,
// enumerated by check/screenList.mjs rather than listed here, so a new screen is
// captured and asserted the first time it exists,
// which is also the point: a shape should be eyeballed, not inferred, and this
// is that instinct applied to the whole app. The PNGs are how a person, or Claude,
// sees what the change actually did instead of inferring it from source.
//
// No browser is downloaded to run this. It uses the Chromium already in the
// Playwright cache and says so plainly when there is none, which is why
// playwright-core is the dependency: it never fetches anything, and an
// explicit executablePath means the driver's version does not have to match
// the cached browser's revision.

// First, for its side effect: logs in, and authenticates every fetch below.
import { ORIGIN, sessionCookie } from '../check/auth.mjs'
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright-core'
import { findBrowser } from '../check/browser.mjs'
import { report } from '../check/harness.mjs'
import { screenList } from '../check/screenList.mjs'
import { leaks } from '../check/secrets.mjs'
import { alignmentAudit } from '../check/alignment.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const uiRoot = join(here, '..', '..')
const outDir = join(uiRoot, 'screens')

const captureOnly = process.argv.includes('--capture-only')

const { check, note, done } = report()

const browser = findBrowser()
if (!browser.path) {
  console.error(`no browser: ${browser.why}`)
  process.exit(1)
}
note(`chromium: ${browser.why}`)

if (!sessionCookie) {
  console.error('no admin session: set DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD')
  process.exit(1)
}

// One per destination, plus the panes, sections and sheets behind them:
// check/screenList.mjs, shared with phone.check.mjs so both walk the same app.
const { screens: SCREENS, someModel } = await screenList()

mkdirSync(outDir, { recursive: true })

const engine = await chromium.launch({ executablePath: browser.path })
// Two pages: one signed in as the check admin, and one with no session for
// the login screen -- which a signed-in browser is redirected away from.
const pageOptions = { viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce', colorScheme: 'dark' }
// The widths the alignment audit measures each page at: the shot's, a laptop,
// a phone.
const ALIGN_WIDTHS = [1440, 1024, 390]
const authed = await engine.newPage(pageOptions)
await authed.context().addCookies([sessionCookie])
const anon = await engine.newPage(pageOptions)

const transcript = []

for (const [name, path] of SCREENS) {
  const page = name === 'login' ? anon : authed
  const errors = []
  const badRequests = []
  const offsite = []
  const onConsole = (m) => {
    // 'Failed to load resource' is a response the handler below already judges,
    // by origin. Counting it here too would fail the run on a third party.
    if (m.type() === 'error' && !m.text().startsWith('Failed to load resource')) errors.push(m.text())
  }
  const onPageError = (e) => errors.push(`uncaught: ${e.message}`)
  const onResponse = (r) => {
    if (r.status() < 400) return
    // Only this coordinator's own answers are this UI's fault. The publisher
    // avatars come straight from huggingface.co and come back 429 in bulk, and
    // failing the gate on somebody else's rate limiter would make it useless.
    // They are still recorded -- see screens/console.txt.
    if (r.url().startsWith(ORIGIN)) badRequests.push(`${r.status()} ${r.url()}`)
    else offsite.push(`${r.status()} ${r.url()}`)
  }
  page.on('console', onConsole)
  page.on('pageerror', onPageError)
  page.on('response', onResponse)

  await page.goto(`${ORIGIN}${path}`, { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {})
  // The particle field never goes idle; give it one frame and freeze it, so a
  // screenshot is of a screen rather than of an animation mid-stride.
  await page.addStyleTag({ content: '*,*::before,*::after{animation:none !important;transition:none !important}' })

  const shot = join(outDir, `${name}.png`)
  await page.screenshot({ path: shot })

  const rootHeight = await page.evaluate(() => document.getElementById('root')?.getBoundingClientRect().height ?? 0)
  const text = await page.evaluate(() => document.body.innerText ?? '')
  // Alignment breaks where text wraps, and at 1440 almost nothing wraps: the
  // first sweep found every table bounce at 1024 and 390 and none here. So the
  // same page is re-measured narrower -- a resize, not a reload or a shot.
  const misaligned = []
  for (const width of ALIGN_WIDTHS) {
    await page.setViewportSize({ width, height: pageOptions.viewport.height })
    for (const f of await page.evaluate(alignmentAudit)) misaligned.push(`@${width} ${f}`)
  }
  await page.setViewportSize(pageOptions.viewport)

  if (!captureOnly) {
    check(rootHeight > 0, `${name}: #root has rendered something (${Math.round(rootHeight)}px)`)
    check(errors.length === 0, `${name}: no console errors${errors.length ? ` -- ${errors[0].slice(0, 120)}` : ''}`)
    check(badRequests.length === 0, `${name}: the coordinator answered everything it was asked${badRequests.length ? ` -- ${badRequests[0]}` : ''}`)
    if (offsite.length) note(`${name}: ${offsite.length} off-site request(s) failed, not gated -- e.g. ${offsite[0].slice(0, 90)}`)

    const scan = leaks(text)
    if (scan.known === 0) note(`${name}: no stored secrets on this box to look for`)
    else check(!scan.stored, `${name}: none of the ${scan.known} stored secrets is on the screen`)
    check(!scan.derateKey, `${name}: no derate- API key is on the screen`)
    // Controls in one row share a centre line, a table row's cells one
    // baseline -- check/alignment.mjs. Every offender is listed: the first one
    // alone hides whether a fix moved the whole row or one control.
    check(
      misaligned.length === 0,
      `${name}: everything laid out in a row sits on one line` +
        (misaligned.length ? ` -- ${misaligned.length} off:\n      ${misaligned.join('\n      ')}` : ''),
    )
  }

  transcript.push(`${name}  ${path}  root=${Math.round(rootHeight)}px  errors=${errors.length}  assets=${badRequests.length}`)
  for (const e of errors) transcript.push(`    console: ${e}`)
  note(`${name} -> screens/${name}.png`)

  page.off('console', onConsole)
  page.off('pageerror', onPageError)
  page.off('response', onResponse)
}

// The deep-path fallback, which routes.ts names and nothing checked: a screen
// URL typed straight into the bar has to be answered with the app. Break it and
// a shared link 404s only on reload -- the failure that makes people stop
// sharing links.
if (!captureOnly && someModel) {
  // With the Accept header a navigation actually sends. A model id is allowed
  // a dot in it (`Llama-3.1-8B`), so a request for one is indistinguishable
  // from a request for a missing file by path alone -- the header is the whole
  // difference, and both halves of that rule are worth pinning.
  const nav = await fetch(`${ORIGIN}/models/${someModel}`, { headers: { accept: 'text/html,application/xhtml+xml' } })
  check(nav.ok, `a deep path reloaded in a browser is answered by the app (${nav.status})`)

  // The dotted case is about the SHAPE of a path, not about whatever this
  // cluster happens to hold, so it uses the id the docstring itself uses. The
  // first cut asked this of a live model id and passed or failed depending on
  // whether that id had a dot in its last segment.
  const dotted = '/models/meta-llama/Llama-3.1-8B'
  const asDoc = await fetch(`${ORIGIN}${dotted}`, { headers: { accept: 'text/html' } })
  check(asDoc.ok, `a dotted model id is a screen when a browser asks (${asDoc.status})`)
  const asFile = await fetch(`${ORIGIN}${dotted}`, { headers: { accept: '*/*' } })
  check(asFile.status === 404, `and a missing file when it is not a navigation (${asFile.status})`)

  // ...and the exception to it, which matters just as much.
  const missing = await fetch(`${ORIGIN}/assets/index-doesnotexist.js`)
  check(missing.status === 404, `a missing hashed asset stays a 404, not index.html (${missing.status})`)
}

writeFileSync(join(outDir, 'console.txt'), transcript.join('\n') + '\n')
await engine.close()

if (captureOnly) {
  console.log(`\ncaptured ${SCREENS.length} screen(s) into derate/core/frontend/screens/`)
  process.exit(0)
}
done()
