// Every model type through the UI of a stub-engine bed: open the model, pick
// its engine, press Serve, watch the deployment sheet walk the launch phases,
// wait for READY, then use it from the Chat screen the way its modality is
// used (a chat turn, a spoken clip, a transcribed upload) and stop it.
//
// NOT a `*.check.mjs`, on purpose: check.mjs discovers those and runs them
// against $DERATE_CHECK_ORIGIN, :8088 by default -- and this LAUNCHES models.
// It refuses any coordinator whose engines are not the stub engine, which the
// live one never is. The model list is tests/Drate_infrince_data/types.json,
// the same table `python3 -m tests.Drate_infrince --types` launches over the
// API; this is that sweep's other half, the part only a browser sees.
//
//   .omp/skills/derate-testbed/testbed.sh stub
//   TESTBED_ENGINE_IMAGE=derate-local/stub-engine:latest .omp/skills/derate-testbed/testbed.sh up
//   DERATE_CHECK_ORIGIN=http://localhost:18690 DERATE_CHECK_ADMIN_USER=testbed \
//     DERATE_CHECK_ADMIN_PASSWORD=... node src/check/launchwalk.mjs [dense,speech,...]
//
// Screenshots of each type loading and ready land in screens/launchwalk/.
import { ORIGIN, sessionCookie } from './auth.mjs'
import { findBrowser } from './browser.mjs'
import { report, PY_ROOT } from './harness.mjs'
import { chromium } from 'playwright-core'
import { mkdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const TYPES = JSON.parse(readFileSync(join(PY_ROOT, '../../tests/Drate_infrince_data/types.json'), 'utf8')).types
const SHOTS = fileURLToPath(new URL('../../screens/launchwalk/', import.meta.url))
const READY_TIMEOUT_MS = 240_000
// The stub prefixes every answer `stub <engine> · <served> · <architecture>`
// and ends it `heard: <what it was sent>`; the echo is what a reply is found by.
// The phase labels the sheet draws (state/launchPhase.ts), in launch order.
const LOADING = 'Loading onto the GPU'
const STARTING = 'Starting the engine'

const { check, note, done } = report()

const api = async (method, path, body) => {
  const res = await fetch(`${ORIGIN}${path}`, {
    method,
    // The gateway refuses a cookie-carrying write without a same-site Origin.
    headers: { 'content-type': 'application/json', origin: ORIGIN },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await res.text()
  let json = null
  try { json = JSON.parse(text) } catch { /* not JSON */ }
  return { status: res.status, json, text }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

// --- refuse anything but a stub bed ----------------------------------------

const browser = findBrowser()
if (!browser.path) { console.error(`launchwalk: no browser: ${browser.why}`); process.exit(1) }
if (!sessionCookie) {
  console.error('launchwalk: no admin session: set DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD')
  process.exit(1)
}
const runtimes = await api('GET', '/api/runtimes')
const rows = Array.isArray(runtimes.json) ? runtimes.json : (runtimes.json?.runtimes ?? [])
const real = rows.filter((r) => ['vllm', 'sglang', 'llamacpp', 'tts'].includes(r.name) && !String(r.image).includes('stub-engine'))
if (runtimes.status !== 200 || real.length) {
  console.error(`launchwalk: ${ORIGIN} launches real images (${real.map((r) => `${r.name}=${r.image}`).join(', ') || runtimes.status}); ` +
    'start a stub bed: TESTBED_ENGINE_IMAGE=derate-local/stub-engine:latest testbed.sh up')
  process.exit(1)
}

const wanted = (process.argv[2] ?? '').split(',').map((s) => s.trim()).filter(Boolean)
const unknown = wanted.filter((w) => !TYPES.some((t) => t.id === w))
if (unknown.length) { console.error(`launchwalk: unknown type(s) ${unknown.join(', ')}`); process.exit(2) }
// The death row needs an engine argument the UI has no business offering;
// the API sweep holds it.
const walk = TYPES.filter((t) => !t.dies && (!wanted.length || wanted.includes(t.id)))

mkdirSync(SHOTS, { recursive: true })
const engine = await chromium.launch({ executablePath: browser.path })
const page = await engine.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce', colorScheme: 'dark' })
await page.context().addCookies([sessionCookie])
const pageErrors = []
page.on('pageerror', (e) => pageErrors.push(e.message))

const deployments = async () => (await api('GET', '/api/deployments')).json ?? []
const live = (d) => !['stopped', 'failed'].includes(d.state)
const repoOf = (model) => model.replace(/^hf:\/\//, '').split('/').slice(0, 2).join('/')

async function stopAll(model) {
  for (const d of (await deployments()).filter((d) => live(d) && repoOf(d.model_id ?? '') === repoOf(model))) {
    await api('DELETE', `/api/deployments/${d.deployment_id}`)
  }
}

/** The deployment sheet as the operator sees it: whether it is open at all
 *  (`.depgrid`), and while it is starting, the step drawn as current and the
 *  progress bar's label. */
const sheet = () => page.evaluate(() => {
  const open = document.querySelector('.depgrid') !== null
  const head = [...document.querySelectorAll('div.sub')].find((el) => el.textContent?.trim() === 'what it is doing')
  if (!head) return { open, starting: false, step: null, bar: null }
  const box = head.parentElement
  const now = [...box.querySelectorAll('li.label')].find((li) => getComputedStyle(li).fontWeight === '500')
  const bar = [...box.querySelectorAll('[role="img"]')].map((el) => el.getAttribute('aria-label') ?? '').find((l) => /percent|no progress figure/.test(l))
  return { open, starting: true, step: now?.textContent?.trim() ?? null, bar: bar ?? null }
})

/** From planner defaults, every time: the page preloads this model's last
 *  run (`profiles.ts::preloadChoice`), and the API sweep's or a previous
 *  walk's settings must not ride into this launch. */
async function plannerDefaults() {
  await page.getByRole('tab', { name: /advanced/i }).first().click()
  const reset = page.getByRole('button', { name: /^Planner defaults$/ })
  await reset.first().waitFor({ timeout: 10_000 })
  await reset.first().click()
}

/** The engine radio, or why it cannot be picked (the row says so itself:
 *  `Does not load gguf; this variant is gguf.`). */
async function chooseEngine(runtime) {
  const radio = page.locator(`.mdl-engines input[type="radio"][id$="-rt-${runtime}"]`)
  if (!(await radio.isVisible().catch(() => false))) await page.getByText(/^Engine — /).first().click()
  if (!(await radio.isEnabled())) {
    const why = await page.locator('.mdl-engine', { has: radio }).innerText().catch(() => '')
    return `disabled: ${why.replace(/\s+/g, ' ').slice(0, 200)}`
  }
  if (!(await radio.isChecked())) await radio.check()
  return (await radio.isChecked()) ? null : 'did not stay checked'
}

/** Exactly the checkpoint the table names, off the Serve pane's quant list --
 *  the page opens on the ladder's recommendation, which is the highest
 *  precision that fits across the whole model family, not the repository the
 *  URL names (`quantPicks.ts::defaultVariant`). */
async function chooseVariant(t) {
  const repo = repoOf(t.model)
  const quant = t.model.endsWith('.gguf') ? t.model.match(/[-.]([A-Z0-9_]+)\.gguf$/i)?.[1]?.toUpperCase() : null
  const tiers = page.locator('.mdl-tiers [role="tab"]')
  for (let i = 0; i < (await tiers.count()); i++) {
    await tiers.nth(i).click()
    let rows = page.locator('label.mdl-qrow').filter({ has: page.locator(`span[title="${repo}"]`) })
    if (quant) rows = rows.filter({ has: page.locator('.mdl-qrow-line .mono', { hasText: new RegExp(`^${quant}$`, 'i') }) })
    if (await rows.count()) {
      await rows.first().click()
      return null
    }
  }
  return `the quant list has no row for ${repo}${quant ? ` ${quant}` : ''}`
}

async function trustRemoteCode() {
  await page.getByText(/^API — /).first().click()
  const box = page.locator('label.mdl-check', { hasText: 'Trust remote code' }).locator('input')
  await box.waitFor({ timeout: 10_000 })
  await box.check()
}

async function serve(t) {
  await page.goto(`${ORIGIN}/models/${repoOf(t.model)}`, { waitUntil: 'networkidle' })
  await plannerDefaults()
  await page.getByRole('tab', { name: /^serve/i }).first().click()
  const variant = await chooseVariant(t)
  check(variant === null, `${t.id}: the Serve pane offers ${t.model}${variant ? `: ${variant}` : ''}`)
  if (variant) return null
  await page.getByRole('tab', { name: /advanced/i }).first().click()
  const engine = await chooseEngine(t.runtime)
  check(engine === null, `${t.id}: the ${t.runtime} engine is selectable${engine ? `: ${engine}` : ''}`)
  if (engine) return null
  if (t.trust_remote_code) await trustRemoteCode()
  await page.getByRole('tab', { name: /^serve/i }).first().click()
  const button = page.locator('button.mdl-primary', { hasText: /^(Serve|Download and serve|Serve anyway)$/ })
  await button.first().waitFor({ timeout: 30_000 }).catch(() => {})
  if (!(await button.count())) {
    const verdict = await page.locator('section.mdl-verdict').first().innerText().catch(() => '')
    return { refused: verdict || 'no Serve button on the model page' }
  }
  // Every model in types.json is cached on this box; a button that would
  // download means the page picked something else, and pressing it would
  // pull gigabytes into the shared cache.
  const label = (await button.first().innerText()).trim()
  check(label !== 'Download and serve', `${t.id}: the button reads "${label}" (the weights are cached here)`)
  if (label === 'Download and serve') return null
  const before = new Set((await deployments()).map((d) => d.deployment_id))
  await button.first().click()
  for (let i = 0; i < 60; i++) {
    const fresh = (await deployments()).find((d) => !before.has(d.deployment_id))
    if (fresh) {
      await page.waitForURL(/\/cluster/, { timeout: 15_000 }).catch(() => {})
      return { dep: fresh }
    }
    const error = await page.locator('.mdl-error').first().innerText({ timeout: 200 }).catch(() => '')
    if (error) return { refused: error }
    await sleep(500)
  }
  return { refused: 'Serve was pressed and no deployment appeared' }
}

/** The deployment's own sheet (`?open=dep:<served name>`), over the cluster
 *  screen Serve landed on. */
const openSheet = (served) =>
  page.goto(`${ORIGIN}/cluster?open=dep:${encodeURIComponent(served)}`, { waitUntil: 'domcontentloaded' })

async function watch(t, dep) {
  const steps = []
  const bars = new Set()
  let shotLoading = false
  const deadline = Date.now() + READY_TIMEOUT_MS
  let row = dep
  await openSheet(dep.served_name)
  while (Date.now() < deadline) {
    const s = await sheet().catch(() => null)
    if (s?.step && steps.at(-1) !== s.step) steps.push(s.step)
    if (s?.bar) bars.add(s.bar)
    if (s?.step === LOADING && !shotLoading) {
      await page.screenshot({ path: join(SHOTS, `${t.id}-loading.png`) })
      shotLoading = true
    }
    row = (await api('GET', `/api/deployments/${dep.deployment_id}`)).json ?? row
    if (['ready', 'failed', 'stopped'].includes(row.state)) break
    await sleep(300)
  }
  return { steps, bars: [...bars], row }
}

async function chat(t, served) {
  await page.goto(`${ORIGIN}/chat?dep=${encodeURIComponent(served)}`, { waitUntil: 'networkidle' })
  const said = `launchwalk ${t.id} ${Date.now() % 100000}`
  if (t.modality === 'transcription') {
    const wav = Buffer.alloc(44 + 3200)
    wav.write('RIFF', 0); wav.writeUInt32LE(36 + 3200, 4); wav.write('WAVEfmt ', 8)
    wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22)
    wav.writeUInt32LE(16000, 24); wav.writeUInt32LE(32000, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34)
    wav.write('data', 36); wav.writeUInt32LE(3200, 40)
    await page.setInputFiles('#chat-file', { name: 'clip.wav', mimeType: 'audio/wav', buffer: wav })
    await page.getByRole('button', { name: /^Transcribe$/ }).click()
    const answer = page.getByText(`heard ${wav.length} bytes of audio`)
    return answer.first().waitFor({ timeout: 30_000 }).then(() => null, () => 'no transcript naming the upload appeared')
  }
  await page.fill('#chat-input', said)
  if (t.modality === 'speech') {
    await page.getByRole('button', { name: /^Speak$/ }).click()
    return page.locator('audio').first().waitFor({ timeout: 30_000 }).then(() => null, () => 'no clip appeared')
  }
  await page.getByRole('button', { name: /^Send$/ }).click()
  const reply = page.getByText(`heard: ${said}`)
  return reply.first().waitFor({ timeout: 30_000 }).then(() => null, () => 'no stub reply echoing the turn appeared')
}

for (const t of walk) {
  note(`${t.id}: ${t.title} -- ${t.model} on ${t.runtime}`)
  await stopAll(t.model)
  let dep = null
  try {
    const served = await serve(t)
    if (!served) continue
    if (served.refused) {
      // A refusal passes only where types.json says the product refuses this
      // type, and only in the words it says; anything else is a finding.
      const said = served.refused.replace(/\s+/g, ' ')
      check(Boolean(t.refused) && said.includes(t.refused),
        `${t.id}: refused on screen${t.refused ? `, as expected ("${t.refused}")` : ''}: ${said.slice(0, 240)}`)
      await page.screenshot({ path: join(SHOTS, `${t.id}-refused.png`) })
      continue
    }
    dep = served.dep
    check(page.url().includes('/cluster'), `${t.id}: Serve opened the cluster screen (${new URL(page.url()).pathname})`)
    const { steps, bars, row } = await watch(t, dep)
    const order = steps.filter((s) => s === LOADING || s === STARTING)
    check(order[0] === LOADING && order.includes(STARTING),
      `${t.id}: the sheet walked ${steps.join(' -> ') || 'nothing'}`)
    // The sheet polls every 2 s, so the last count can fall between polls;
    // what is held is that a measured figure was drawn at all.
    check(t.runtime === 'llamacpp' || bars.some((b) => /\d+ percent/.test(b)),
      `${t.id}: the progress bar counted the shards (${bars.filter((b) => /percent/.test(b)).join('; ') || 'never a figure'})`)
    check(row.state === 'ready', `${t.id}: ${row.served_name} is ${row.state}${row.last_error ? `: ${row.last_error.slice(0, 200)}` : ''}`)
    if (row.state !== 'ready') continue
    await openSheet(row.served_name)
    await page.waitForLoadState('networkidle')
    const ready = await sheet()
    check(ready.open && !ready.starting, `${t.id}: the READY sheet is open and no longer shows the Starting block`)
    await page.screenshot({ path: join(SHOTS, `${t.id}-ready.png`) })
    const problem = await chat(t, row.served_name)
    check(problem === null, `${t.id}: used from Chat as ${t.modality}${problem ? `: ${problem}` : ''}`)
    await page.screenshot({ path: join(SHOTS, `${t.id}-chat.png`) })
  } finally {
    if (dep) await api('DELETE', `/api/deployments/${dep.deployment_id}`)
  }
}

check(pageErrors.length === 0, `no uncaught page error${pageErrors.length ? `: ${pageErrors[0]}` : ''}`)
await engine.close()
note(`screenshots: ${SHOTS}`)
done()
