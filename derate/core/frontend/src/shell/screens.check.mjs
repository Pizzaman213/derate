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
// enumerated from `DESTINATIONS` there rather than listed here, so a new screen
// is captured and asserted the first time it exists,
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
import { sessionCookie } from '../check/auth.mjs'
import { execFileSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright-core'
import { findBrowser } from '../check/browser.mjs'
import { load, report, PY_ROOT } from '../check/harness.mjs'
import { alignmentAudit } from '../check/alignment.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const uiRoot = join(here, '..', '..')
const outDir = join(uiRoot, 'screens')

const ORIGIN = process.env.DERATE_CHECK_ORIGIN ?? 'http://localhost:8088'
const captureOnly = process.argv.includes('--capture-only')

const { check, note, done } = report()

const browser = findBrowser()
if (!browser.path) {
  console.error(`no browser: ${browser.why}`)
  process.exit(1)
}
note(`chromium: ${browser.why}`)

const get = async (p) => (await fetch(`${ORIGIN}${p}`)).json()

if (!sessionCookie) {
  console.error('no admin session: set DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD')
  process.exit(1)
}

// Ids come off the live coordinator rather than being written down here. A
// hardcoded model id rots the moment the cluster changes, and a verifier that
// silently walks a 404 is worse than one that does not walk it at all.
const [models, topology, deployments, keys] = await Promise.all([
  get('/api/models').catch(() => null),
  get('/api/topology').catch(() => null),
  get('/api/deployments').catch(() => null),
  get('/api/keys').catch(() => null),
])
const someNode = topology?.nodes?.[0]?.node_id ?? null
// The deployment sheet is a page in its own right -- two columns, the backend
// log filling the right one -- and like the node sheet it is a sheet over a
// destination rather than a destination, so neither comes from routes.ts.
// A live row is preferred: the sheet of a stopped one is mostly dashes, and
// asking a stopped one for its log costs a cross-node read of the agent's log.
const depRank = (s) =>
  s === 'ready' ? 0 : s === 'degraded' ? 1 : s === 'launching' || s === 'planned' ? 2 : 3
const depRows = Array.isArray(deployments) ? deployments : (deployments?.deployments ?? [])
const someDep = [...depRows].sort((a, b) => depRank(a.state) - depRank(b.state))[0]?.served_name ?? null
// The model page plans what it opens, so a model serving here is preferred:
// the first listed may be one no machine here has an engine image for, and its
// plan answers a true 400 (Audio8-TTS on the 3090 bed, no amd64 tts image).
const modelRows = models?.models ?? (Array.isArray(models) ? models : [])
const serving = new Set(depRows.filter((d) => d.state === 'ready').map((d) => d.model_id))
const someModel = (modelRows.find((m) => serving.has(m.model_id)) ?? modelRows[0])?.model_id ?? null
// A key that exists on this coordinator, for its detail page. Setup always
// leaves one (the default key).
const someKey = Array.isArray(keys) ? (keys.find((k) => !k.is_admin_key) ?? keys[0])?.key_id : null

// Whether a secret reached the screen is asked with the server's own
// Redactor, primed with the REAL stored values -- not with a shape heuristic
// run over the page text. The first cut of this used looks_like_secret() on
// every long word and flagged `audeering/wav2vec2-...`: a model id is exactly
// as long and as random-looking as a key, so a shape test over rendered text
// can only cry wolf. Comparing against what is actually in the store cannot.
const secretScan = (text) =>
  JSON.parse(execFileSync('python3', ['-c', [
    'import json, sys',
    'from backend.serving.providers.state.secrets import Redactor, SecretStore',
    'store = SecretStore()',
    'values = [v for v in store._load_file().values() if v]',
    'values += [v for k, v in __import__("os").environ.items() if k.endswith("_API_KEY") and v]',
    // The ChatGPT sign-in tokens live in oauth.json, not secrets.json.
    'from backend.core.paths import data_dir',
    'from backend.serving.providers.state.oauth_store import OAuthStore',
    'values += [v for v in OAuthStore(data_dir() / "oauth.json", redactor=Redactor()).token_values() if v]',
    'r = Redactor()',
    '[r.remember(v) for v in values]',
    'text = sys.stdin.read()',
    'print(json.dumps({"known": len(values), "leaked": r.contains_secret(text)}))',
  ].join('\n')], { input: text, cwd: PY_ROOT, encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 }))

/** derate's own key shape. Mirrors api/redact.ts KEY_PATTERN. Unlike a provider
 *  key this one has a fixed, unmistakable shape, so a shape test over the
 *  rendered text cannot cry wolf the way the one above did. */
const KEY_PATTERN = /\bderate-[a-z0-9]{10}_[A-Za-z0-9_-]{32,}/

// One per destination, read out of the scheme rather than written down here.
// This was a literal array of seven paths under a header that already claimed
// it was "one per destination in state/routes.ts", and the two disagreed the
// moment an eighth was added: `/speech` shipped, and the only verifier that
// opens a real browser did not know it existed. Same rule as `check.mjs`
// discovering verifiers instead of listing them -- a list stops covering the
// newest thing at exactly the moment somebody adds one.
//
// The name is the FIRST segment, so `screens/<dest>.png` keeps the filenames it
// had -- /settings now writes its section into the path (`/settings/connection`),
// and the whole path as a name would be a subdirectory the write fails on.
// The panes of /usage and the sections of /settings are not destinations, so
// the walk does not reach them; they are read out of the scheme too
// (`USAGE_SUBS`, `SETTINGS_SUBS`), and each one's default is the bare name.
const routes = await load(import.meta.url, '../state/routes.ts')
const blank = routes.parse('/')
const SCREENS = routes.DESTINATIONS.map((dest) => {
  const path = routes.href({ ...blank, dest })
  return [path.split(/[/?]/)[1], path]
})
for (const sub of routes.USAGE_SUBS) {
  if (sub !== 'overview') SCREENS.push([`usage-${sub}`, routes.href({ ...blank, dest: 'usage', sub })])
}
for (const section of routes.SETTINGS_SUBS) {
  if (section !== 'connection') {
    SCREENS.push([`settings-${section}`, routes.href({ ...blank, dest: 'settings', section })])
  }
}
if (someModel) SCREENS.push(['model-detail', `/models/${someModel}`])
if (someNode) SCREENS.push(['node-sheet', `/cluster?open=node:${someNode}`])
if (someDep) SCREENS.push(['dep-sheet', `/dashboard?open=dep:${encodeURIComponent(someDep)}`])
if (someKey) SCREENS.push(['keys-detail', routes.href({ ...blank, dest: 'usage', sub: 'keys', key: someKey })])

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

    const scan = secretScan(text)
    if (scan.known === 0) note(`${name}: no stored secrets on this box to look for`)
    else check(!scan.leaked, `${name}: none of the ${scan.known} stored secrets is on the screen`)
    check(!KEY_PATTERN.test(text), `${name}: no derate- API key is on the screen`)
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
