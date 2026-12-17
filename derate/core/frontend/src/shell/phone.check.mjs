// requires: browser coordinator -- it opens the real screens at phone size
//
// Every screen, pane, section and sheet on two phones, with touch on.
//
//   node src/shell/phone.check.mjs                 assert, and capture
//   node src/shell/phone.check.mjs --capture-only  capture only
//   node src/shell/phone.check.mjs usage cluster   only names containing these
//
// Writes screens/phone/<name>.png (390x844, light) and <name>-360.png (360x740,
// dark), whole page. What fails is in check/phoneAudit.mjs: content cut off at
// the edge, a control too small to hit, a field iOS would zoom into, the bottom
// bar over the last line, a sheet whose Close is off the screen.
//
// Desktop Chromium emulating a phone is not a phone: the on-screen keyboard,
// the notch and Safari's own behaviour are not proved here.

// First, for its side effect: logs in, and authenticates every fetch below.
import { ORIGIN, sessionCookie } from '../check/auth.mjs'
import { mkdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright-core'
import { findBrowser } from '../check/browser.mjs'
import { report } from '../check/harness.mjs'
import { coveredByBar, phoneAudit } from '../check/phoneAudit.mjs'
import { screenList } from '../check/screenList.mjs'
import { leaks } from '../check/secrets.mjs'

const outDir = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'screens', 'phone')
const captureOnly = process.argv.includes('--capture-only')
const only = process.argv.slice(2).filter((a) => !a.startsWith('--'))
const { check, note, done } = report()

const browser = findBrowser()
if (!browser.path || !sessionCookie) {
  console.error(browser.path ? 'no admin session: set DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD' : `no browser: ${browser.why}`)
  process.exit(1)
}

const PHONES = [
  { suffix: '', viewport: { width: 390, height: 844 }, colorScheme: 'light' },
  { suffix: '-360', viewport: { width: 360, height: 740 }, colorScheme: 'dark' },
]

const tap = (name, role = 'button') => (page) => page.getByRole(role, { name }).filter({ visible: true }).first().tap({ timeout: 5000 })
/** States that are a tap away rather than a URL away: name, path, the tap, and
 *  what is on the screen once it worked. A tap that lands on nothing does not
 *  throw, so without the last one the picture is of a panel that never opened. */
const TAPPED = [
  ['more', '/dashboard', tap('More'), '[role="dialog"] .taplist'],
  ['status', '/dashboard', tap(/^Status/), '.statussheet'],
  ['dashboard-headroom', '/dashboard', tap('Headroom', 'tab'), '[role="tab"][aria-selected="true"]:text-is("Headroom")'],
  ['dashboard-telemetry', '/dashboard', tap('Telemetry', 'tab'), '[role="tab"][aria-selected="true"]:text-is("Telemetry")'],
  ['cluster-canvas', '/cluster', tap('Canvas'), '.react-flow__node'],
  ['cluster-route', '/cluster', (page) => page.locator('.clusterlist summary').first().tap({ timeout: 5000 }), '.clusterlist details[open] .taprow-more'],
  ['chat-models', '/chat', tap(/^Model:/), '[role="dialog"] .chatlist'],
  ['chat-options', '/chat', tap('Message options'), '.composer-options'],
  ['settings-picker', '/settings', tap(/Settings sections/, 'combobox'), '[role="listbox"]'],
  ['models-filters', '/models', tap('Filters'), '.mdl-fmenu-panel'],
  ['models-downloads', '/models', tap(/^Downloads/), '.mdl-search-btn[aria-pressed="true"]'],
  ['models-provider', '/models', tap('Provider'), '[role="dialog"]'],
  ['models-views', '/models', tap('View', 'combobox'), '[role="listbox"]'],
  ['models-hub', '/models', async (page) => {
    await tap('View', 'combobox')(page)
    await tap(/Hugging Face|Hub/, 'option')(page)
  }, '.mdl-hub'],
  ['usage-filters', '/usage/requests', tap(/^Filters/), '.filters-fields'],
  ['usage-newkey', '/usage/keys', tap(/New key/), '[role="dialog"] #kc-notes'],
  ['apps-add', '/apps', tap(/Add app/), '.appdialog'],
  ['apps-details', '/apps', tap('Details'), '[role="dialog"]'],
  ['audit-filters', '/settings/audit', tap(/^Filters/), '.filters-fields'],
  ['audit-event', '/settings/audit', (page) => page.locator('#au-log tbody tr button').first().tap({ timeout: 5000 }), '#au-tab-actor[aria-selected="true"]'],
  ['settings-tailscale', '/settings', tap('Tailscale setup'), 'button:text-is("Hide setup")'],
  ['models-search', '/models', async (page) => {
    await tap('Search models', 'combobox')(page)
    await page.keyboard.type('qwen')
  }, '#mdl-suggest'],
  // A model that is not running: the launch form, its verdict and the dock.
  ['model-launch', '/models', (page) => page.locator('.mdl-row:not(:has([aria-label="Running"]))').first().tap({ timeout: 15000 }), '.mdl-verdict[aria-busy="false"]'],
]
/** A cluster with everything wrong at once, in one unbroken token: what an
 *  engine really answers when an image is missing. The live one is usually
 *  well, and these are the sentences nobody may lose the end of. */
const FAULT = `manifest for registry.example/org/image@sha256:${'0123456789abcdef'.repeat(4)} not found`
const FAULTED = {
  '/api/cluster': (c) => {
    for (const n of c.nodes) Object.assign(n, { eligible: false, ineligible_reason: FAULT })
  },
  '/api/deployments': (ds) => {
    for (const d of ds) Object.assign(d, { state: 'failed', last_error: FAULT })
  },
  '/api/routing': (configs) => {
    for (const t of configs[0]?.targets ?? []) Object.assign(t, { healthy: false, kind: 'remote', target_id: 'down:x' })
  },
  '/api/providers': (ps) => void ps.push({ ...ps[0], provider_id: 'down', display_name: 'down', models: [], last_error: FAULT }),
}
const FAULTS = [
  ['faults-dashboard', '/dashboard'],
  ['faults-chat', '/chat'],
  ['faults-status', '/dashboard', tap(/^Status/), '.statussheet'],
]
/** Back closes these and stays on the page under them. */
const COVERS = ['more', 'status', 'chat-models']
const MODEL_SECTIONS = ['Advanced', 'Profiles', 'Benchmarks', 'History', 'Hugging Face']

const { screens, someModel } = await screenList()
const modelSections = (someModel ? MODEL_SECTIONS : []).map((name) => [
  `model-${name.toLowerCase().replace(/ .*/, '')}`,
  `/models/${someModel}`,
  async (page) => {
    await tap(/Model sections/, 'combobox')(page)
    await tap(name, 'option')(page)
  },
  `[role="combobox"][aria-label="Model sections"]:has-text("${name}")`,
])
const steps = [...screens, ...TAPPED, ...modelSections, ...FAULTS].filter(([name]) => only.length === 0 || only.some((q) => name.includes(q)))
mkdirSync(outDir, { recursive: true })
const engine = await chromium.launch({ executablePath: browser.path })

const list = (xs) => (xs.length ? ` -- ${xs.length}:\n      ${xs.slice(0, 40).join('\n      ')}` : '')

for (const { suffix, viewport, colorScheme } of PHONES) {
  const options = { viewport, colorScheme, hasTouch: true, isMobile: true, deviceScaleFactor: 2, reducedMotion: 'reduce' }
  const signedIn = await engine.newContext(options)
  await signedIn.addCookies([sessionCookie])
  // The app remembers a view and a section between visits; one step's choice is
  // not the next one's starting point.
  await signedIn.addInitScript(() => localStorage.clear())
  const authed = await signedIn.newPage()
  const anon = await (await engine.newContext(options)).newPage()

  for (const [name, path, act, shows] of steps) {
    const page = name === 'login' ? anon : authed
    const at = `${name} @${viewport.width}`
    await page.unrouteAll()
    if (name.startsWith('faults'))
      for (const [url, spoil] of Object.entries(FAULTED))
        await page.route((u) => u.pathname === url, async (route) => {
          // Never thrown: Playwright's message carries the session cookie.
          try {
            const response = await route.fetch()
            const json = await response.json()
            spoil(json)
            await route.fulfill({ response, json })
          } catch {
            await route.abort().catch(() => {})
          }
        })
    await page.goto(`${ORIGIN}${path}`, { waitUntil: 'domcontentloaded' })
    await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {})
    await page.addStyleTag({ content: '*,*::before,*::after{animation:none !important;transition:none !important}' })
    if (act) {
      const failed = await act(page)
        .then(() => page.locator(shows).filter({ visible: true }).first().waitFor({ timeout: 60000 }))
        .then(() => null, (e) => e.message.split('\n')[0])
      if (!captureOnly) check(failed === null, `${at}: opens with a tap${failed ? ` -- ${failed}` : ''}`)
      if (failed) continue
      await page.waitForTimeout(400)
    }
    // Asked first, and even when only capturing: a picture with a key in it is
    // not one to keep.
    const { stored, derateKey } = leaks(await page.evaluate(() => document.body.innerText))
    check(!stored && !derateKey, `${at}: no secret is on the screen`)
    if (stored || derateKey) continue
    await page.screenshot({ path: join(outDir, `${name}${suffix}.png`), fullPage: true })
    if (captureOnly) continue

    const found = await page.evaluate(phoneAudit)
    check(found.offscreen.length === 0, `${at}: nothing is cut off at the edge${list(found.offscreen)}`)
    check(found.small.length === 0, `${at}: every control is big enough to touch${list(found.small)}`)
    check(found.zooms.length === 0, `${at}: no field makes iOS zoom in${list(found.zooms)}`)

    if (await page.locator('[role="dialog"]').count()) {
      const close = await page.locator('[role="dialog"]').last().getByRole('button', { name: /^Close/ }).first().boundingBox({ timeout: 2000 }).catch(() => null)
      check(
        close !== null && close.y >= 0 && close.y + close.height <= viewport.height && close.x + close.width <= viewport.width,
        `${at}: Close is on the screen`,
      )
    } else {
      const covered = await page.evaluate(coveredByBar)
      if (covered !== null) check(covered === 0, `${at}: the bottom bar covers nothing${covered ? ` -- ${covered}px of the last line` : ''}`)
    }
    if (name === 'faults-chat') {
      const send = await page.locator('.composer').boundingBox()
      const bar = await page.locator('.bottomnav').boundingBox()
      check(send.y + send.height <= bar.y + 1, `${at}: the composer is in view under a health banner`)
    }
    if (COVERS.includes(name)) {
      const was = page.url()
      await page.goBack()
      await page.waitForTimeout(200)
      check(page.url() === was && (await page.locator('[role="dialog"]').count()) === 0, `${at}: Back closes it and stays on the page`)
    }
  }
}
await engine.close()
note(`captured into ${outDir}`)
if (captureOnly) process.exit(0)
done()
