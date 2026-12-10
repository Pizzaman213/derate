// One screenshot of one section of one screen, on a bed -- for a PR's pictures
// of a state `npm run screens` does not reach (a disclosure opened, a query set).
//
//   DERATE_CHECK_ORIGIN=http://localhost:18780 \
//   DERATE_CHECK_ADMIN_USER=testbed DERATE_CHECK_ADMIN_PASSWORD="$(cat .../creds)" \
//     node src/check/shoot.mjs OUT.png '/models/Qwen/Qwen3-0.6B?on=spark-26af,spark-4d38' \
//       [--tab Advanced] [--open 'Machines & split'] [--log-plan]
//
// --tab clicks a tab by name; --open clicks the disclosure whose summary starts
// with that text and crops to it (without it, the viewport is captured).
// --log-plan prints each POST /api/plan body and its verdict, which is how a
// sentence on screen is checked against the verdict beside it.
// Prints the captured text, so a contradiction shows without opening the PNG --
// open it anyway: it is the only check that sees what shipped.
import { sessionCookie, ORIGIN } from './auth.mjs'
import { chromium } from 'playwright-core'
import { findBrowser } from './browser.mjs'

const args = process.argv.slice(2)
const flag = (name) => {
  const i = args.indexOf(name)
  if (i < 0) return null
  const [, value] = args.splice(i, 2)
  return value
}
const logPlan = args.includes('--log-plan') && args.splice(args.indexOf('--log-plan'), 1)
const tab = flag('--tab')
const open = flag('--open')
const [out, path] = args
if (!out || !path) {
  console.error('usage: shoot.mjs OUT.png /path?query [--tab NAME] [--open SUMMARY] [--log-plan]')
  process.exit(2)
}
if (!sessionCookie) {
  console.error('no admin session: set DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD')
  process.exit(1)
}

const browser = await chromium.launch({ executablePath: findBrowser().path })
const ctx = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
await ctx.addCookies([sessionCookie])
const page = await ctx.newPage()
if (logPlan) {
  page.on('response', async (r) => {
    // /api/plan itself; /api/plan/concurrency and friends carry no verdict.
    if (new URL(r.url()).pathname !== '/api/plan' || r.request().method() !== 'POST') return
    const j = await r.json().catch(() => null)
    const fit = j?.fit_live ?? j?.fit
    console.log('plan request', r.request().postData())
    console.log('plan verdict', fit?.verdict, '|', j?.plan?.reason)
  })
}
await page.goto(`${ORIGIN}${path}`, { waitUntil: 'networkidle' })
if (tab) {
  // A fresh coordinator resolves the model before the sheet's tabs exist.
  await page.getByRole('tab', { name: new RegExp(`^${tab}$`, 'i') }).first().click({ timeout: 90_000 })
  await page.waitForTimeout(1500)
}
let target = null
if (open) {
  const summary = page.getByText(new RegExp(`^${open.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`)).first()
  await summary.click()
  await page.waitForTimeout(2500)
  target = summary.locator('xpath=ancestor-or-self::button[1]/..')
  await target.evaluate((el) => el.scrollIntoView({ block: 'start' }))
  await page.waitForTimeout(500)
  await target.screenshot({ path: out })
} else {
  await page.screenshot({ path: out })
}
const text = await (target ?? page.locator('body')).innerText()
console.log('wrote', out, '|', text.slice(0, 600).replace(/\n+/g, ' / '))
await browser.close()
