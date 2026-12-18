// requires: browser coordinator -- clicks suggested models, and the sizes offered for one
//
// Opening a model names the model and nothing else, so derate chooses the
// size. The suggestions carry a context and a request count of their own, and a
// click used to put both in the URL: Qwen3-Embedding-0.6B opened at 32,768 x 32,
// 112 GiB of cache for a 0.6B model, "Won't fit", and "you set this" over
// numbers nobody had typed.

import { ORIGIN, sessionCookie } from '../../check/auth.mjs'
import { chromium } from 'playwright-core'
import { findBrowser } from '../../check/browser.mjs'
import { report } from '../../check/harness.mjs'

const { check, done } = report()
const browser = findBrowser()
if (!browser.path) {
  console.error(`no browser: ${browser.why}`)
  process.exit(1)
}
if (!sessionCookie) {
  console.error('no admin session: set DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD')
  process.exit(1)
}

const suggested = (await (await fetch(`${ORIGIN}/api/catalog`)).json()).map((m) => m.model_id)
const engine = await chromium.launch({ executablePath: browser.path })
const page = await engine.newPage({ viewport: { width: 1440, height: 1000 } })
await page.context().addCookies([sessionCookie])
// No earlier run and no saved setup: either one is a size to open at.
await page.route('**/api/deployments', (r) => (r.request().method() === 'GET' ? r.fulfill({ json: [] }) : r.abort()))
await page.route('**/api/profiles*', (r) => (r.request().method() === 'GET' ? r.fulfill({ json: { profiles: [] } }) : r.abort()))
const open = async (id) => {
  await page.getByPlaceholder(/^Search/).fill(id)
  const row = page.locator('.mdl-row', { hasText: id.split('/')[1] }).first()
  await row.waitFor({ timeout: 20_000 })
  await row.click()
  await page.waitForURL((u) => u.pathname === `/models/${id}`, { timeout: 10_000 }).catch(() => {})
  return new URL(page.url())
}
const sized = (url) => url.searchParams.has('ctx') || url.searchParams.has('seq')

check(suggested.length > 0, 'there are suggestions to click')
for (const id of suggested) {
  await page.goto(`${ORIGIN}/models`, { waitUntil: 'domcontentloaded' })
  const url = await open(id)
  check(url.pathname === `/models/${id}`, `${id} opens (${url.pathname})`)
  check(!sized(url), `${id}: no size in the URL (${url.search || 'none'})`)
}

// Small enough to have sizes to pick from on any machine.
const small = 'Qwen/Qwen3-Embedding-0.6B'
await page.goto(`${ORIGIN}/models`, { waitUntil: 'domcontentloaded' })
await open(small)
const boxes = page.getByRole('group', { name: 'Size' }).getByRole('button')
await boxes.first().waitFor({ timeout: 20_000 })
const count = await boxes.count()
check(count > 1, `the planner's sizes are drawn (${count})`)
const balanced = boxes.filter({ hasText: 'Balanced' })
const other = boxes.filter({ hasNotText: 'Balanced' }).first()
const marked = (b) => b.getAttribute('aria-pressed')
check((await marked(balanced)) === 'true', 'Balanced is marked until somebody picks another')
await other.click()
await page.waitForURL((u) => sized(u), { timeout: 10_000 }).catch(() => {})
check(sized(new URL(page.url())) && (await marked(other)) === 'true', 'another box names its size in the URL and is marked')
await page.waitForFunction(() => document.querySelector('.mdl-verdict')?.getAttribute('aria-busy') === 'false')
await balanced.click()
await page.waitForURL((u) => !sized(u), { timeout: 10_000 }).catch(() => {})
check(!sized(new URL(page.url())) && (await marked(balanced)) === 'true', 'Balanced gives the choice back, and is marked before the new plan lands')

// A size picked for one model is not the next one's.
await other.click()
await page.waitForURL((u) => sized(u), { timeout: 10_000 }).catch(() => {})
const next = await open('Qwen/Qwen3-8B')
check(next.pathname === '/models/Qwen/Qwen3-8B' && !sized(next), `opening another model drops it (${next.search || 'none'})`)
await engine.close()
done()
