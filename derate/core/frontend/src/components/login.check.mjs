// requires: browser
// Mount the real shared presentation and AppGate, intercepting only its app-only HTTP boundary.
import { build } from 'esbuild'
import { parseArgs } from 'node:util'
import { createServer } from 'node:http'
import { mkdir } from 'node:fs/promises'
import { chromium } from 'playwright-core'
import { findBrowser } from '../check/browser.mjs'
import { report } from '../check/harness.mjs'

const { check, done } = report()
const { values: options } = parseArgs({ options: { cdp: { type: 'string' }, screenshots: { type: 'string' }, port: { type: 'string' } } })
const compiled = await build({
  entryPoints: [new URL('./login.fixture.tsx', import.meta.url).pathname],
  bundle: true, write: false, outdir: '/login-fixture', jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"' },
  loader: { '.woff2': 'dataurl', '.woff': 'dataurl' }, logLevel: 'warning',
})
const assets = new Map(compiled.outputFiles.map((file) => [file.path.split('/').at(-1), file.contents]))
const server = createServer((request, response) => {
  const asset = request.url.slice(1)
  if (assets.has(asset)) {
    response.setHeader('Content-Type', asset.endsWith('.css') ? 'text/css' : 'text/javascript')
    response.end(assets.get(asset))
  } else {
    response.setHeader('Content-Type', 'text/html')
    response.end('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/login.fixture.css"><div id="root"></div><script src="/login.fixture.js"></script>')
  }
})
await new Promise((resolve) => server.listen(Number(options.port ?? 0), '127.0.0.1', resolve))
const browser = options.cdp
  ? await chromium.connectOverCDP(options.cdp)
  : await chromium.launch({ executablePath: findBrowser().path, headless: true, args: ['--no-sandbox'] })
// A new context owns every fixture page and leaves existing browser sessions untouched.
const context = await browser.newContext()
const page = await context.newPage()
const origin = `http://127.0.0.1:${server.address().port}`
const title = 'A'.repeat(80)
const warning = 'Server-owned test connection warning.'
const state = { title, authenticated: false, csrf: 'fixture-bootstrap', next: '/editor', transport: 'http', warning }
let stateMode = 'hold'
let releaseState
let releaseLogin
let loginCount = 0
let loginMode = 'refuse'
const errors = []
page.on('pageerror', (error) => errors.push(error.message))
await page.route('**/_derate/state*', async (route) => {
  if (stateMode === 'hold') await new Promise((resolve) => { releaseState = resolve })
  if (stateMode === 'fail') return route.abort('failed')
  await route.fulfill({ json: state })
})
await page.route('**/_derate/login', async (route) => {
  if (route.request().method() !== 'POST') return route.continue()
  loginCount += 1
  await new Promise((resolve) => { releaseLogin = resolve })
  await route.fulfill({ status: loginMode === 'locked' ? 429 : 401,
    headers: loginMode === 'locked' ? { 'Retry-After': '2' } : {},
    json: { error: { message: loginMode === 'locked' ? 'Wait before trying again.' : 'Fixture credential refused.' } } })
})
const capture = async (name) => {
  if (!options.screenshots) return
  await mkdir(options.screenshots, { recursive: true })
  await page.screenshot({ path: `${options.screenshots}/${name}.png`, fullPage: true })
}
const username = page.locator('input[name="username"]')
const password = page.locator('input[name="password"]')
const submit = page.getByRole('button', { name: 'Sign in', exact: true })
const fill = async () => { await username.fill('fixture-user'); await password.fill('fixture-not-a-secret') }
try {
  await page.goto(`${origin}/_derate/login`)
  await page.getByRole('status').waitFor()
  check(await page.getByRole('status').innerText() === 'Loading app login…' && await username.count() === 0,
    'initial bootstrap loading announces status and has no usable credentials')
  await capture('login-loading')
  stateMode = 'fail'; releaseState()
  await page.getByRole('alert').waitFor()
  check((await page.getByRole('alert').innerText()).includes('Cannot reach') && await username.count() === 0,
    'network failure announces a concrete alert without a stale form')
  await capture('login-network-failure')
  stateMode = 'ready'
  await page.getByRole('button', { name: 'Try again' }).click()
  await username.waitFor()
  check(await username.evaluate((node) => node === document.activeElement) && await submit.isDisabled(),
    'retry mounts the form with username focus and empty submit disabled')
  check(await page.getByRole('list', { name: 'Connection security' }).innerText() === warning
    && await page.getByRole('img', { name: 'Warning', exact: true }).count() === 1,
    'HTTP login prominently renders the server warning with its warning icon')
  await capture('login-http-warning')
  await page.keyboard.type('fixture-user')
  await page.keyboard.press('Tab')
  check(await password.evaluate((node) => node === document.activeElement), 'keyboard Tab reaches password')
  check(await password.evaluate((node) => {
    const style = getComputedStyle(node.closest('.pwfield') ?? node)
    return (style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0) || style.boxShadow !== 'none'
  }), 'keyboard password focus has a visible outline or focus ring')
  await page.keyboard.type('fixture-not-a-secret')
  await page.keyboard.press('Enter')
  await page.getByRole('button', { name: 'Signing in…' }).waitFor()
  check(await username.isDisabled() && await password.isDisabled() && await page.locator('form').getAttribute('aria-busy') === 'true',
    'mounted busy form disables credentials and exposes aria-busy')
  await capture('login-busy')
  await page.keyboard.press('Enter')
  check(loginCount === 1, 'busy keyboard submission does not duplicate authentication')
  stateMode = 'hold'
  const refreshing = page.waitForRequest((request) => request.url().includes('/_derate/state'))
  releaseLogin()
  await refreshing
  // The failed attempt cannot settle until its replacement bootstrap is delivered.
  check(await username.isDisabled() && await password.isDisabled(), 'bootstrap refresh keeps mounted credentials disabled')
  await capture('login-bootstrap-refresh')
  stateMode = 'ready'; releaseState()
  await page.getByRole('alert').waitFor()
  await page.waitForFunction(() => document.activeElement?.getAttribute('name') === 'password')
  const errorId = await password.getAttribute('aria-describedby')
  check(await password.inputValue() === '' && await username.inputValue() === 'fixture-user'
    && await password.getAttribute('aria-invalid') === 'true'
    && errorId === await page.getByRole('alert').getAttribute('id'),
    'refusal clears only password, restores password focus and associates one alert')
  await capture('login-refused')
  await fill(); loginMode = 'locked'
  await submit.click()
  await page.getByRole('button', { name: 'Signing in…' }).waitFor()
  releaseLogin()
  await page.getByRole('alert').waitFor()
  await password.fill('fixture-not-a-secret')
  check(await submit.isDisabled() && (await page.getByRole('alert').innerText()).includes('Try again in'),
    'mounted retry deadline disables submit and announces the wait')
  await capture('login-locked')
  await page.waitForFunction(() => !document.querySelector('button[type="submit"]').disabled)
  check(await submit.isEnabled(), 'lock deadline expiry recovers without remounting')
  await password.fill('')
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: 900 })
    const layout = await page.locator('h1').evaluate((heading) => {
      const text = heading.querySelector('span'); const icon = heading.querySelector('svg')
      const bounds = text.getBoundingClientRect()
      const range = document.createRange(); range.selectNodeContents(text)
      return { text: text.textContent, fits: [...range.getClientRects()].every((rect) => rect.left >= 0 && rect.right <= innerWidth),
        scroll: document.documentElement.scrollWidth, width: innerWidth, icon: icon.getBoundingClientRect().width,
        overflow: text.scrollWidth <= text.clientWidth, height: bounds.height }
    })
    check(layout.text === `Sign in to ${title}` && layout.fits && layout.scroll <= layout.width && layout.overflow && layout.icon === 24,
      `${width}px maximum unbroken app title remains fully visible with a nonshrinking lock`)
    if (width === 390) await capture('login-mobile-long-title')
  }
  state.authenticated = true
  await page.goto(`${origin}/_derate/account`)
  await page.getByRole('button', { name: 'Sign out', exact: true }).waitFor()
  check(await page.getByRole('list', { name: 'Connection security' }).innerText() === warning
    && await page.getByRole('link', { name: 'Open app', exact: true }).getAttribute('href') === '/editor',
    'HTTP account retains the same server warning alongside Open and Sign out')
  const accountActions = await page.getByRole('link', { name: 'Open app', exact: true }).evaluate((link) => {
    const style = getComputedStyle(link)
    const bounds = link.getBoundingClientRect()
    return { styled: ['flex', 'inline-flex'].includes(style.display) && style.alignItems === 'center'
      && style.textDecorationLine === 'none' && style.borderTopStyle === 'solid'
      && parseFloat(style.borderTopWidth) > 0
      && parseFloat(style.paddingTop) > 0 && parseFloat(style.paddingLeft) > 0,
      height: bounds.height, width: bounds.width, viewport: innerWidth,
      display: style.display, padding: style.padding, border: style.borderTop, decoration: style.textDecorationLine }
  })
  check(accountActions.styled && accountActions.height >= 24
    && accountActions.width > accountActions.height && accountActions.width < accountActions.viewport,
    `standalone account Open app retains button styling and a usable target: ${JSON.stringify(accountActions)}`)
  await capture('account-http-warning')
  await page.addInitScript(() => {
    Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('Storage denied', 'SecurityError') } })
  })
  const systemBackgrounds = []
  for (const os of ['light', 'dark']) {
    state.authenticated = false
    await page.emulateMedia({ colorScheme: os })
    await page.goto(`${origin}/_derate/login`)
    await username.waitFor()
    const background = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)
    systemBackgrounds.push(background)
    state.authenticated = true
    await page.goto(`${origin}/_derate/account`)
    await page.getByRole('button', { name: 'Sign out', exact: true }).waitFor()
    check(await page.locator('html').getAttribute('data-theme') === null
      && await page.evaluate(() => getComputedStyle(document.body).backgroundColor) === background,
      `system ${os} applies consistently to login and account without browser storage`)
  }
  check(systemBackgrounds[0] !== systemBackgrounds[1], 'OS appearance changes the visible login palette automatically')
  state.authenticated = false
  await page.goto(`${origin}/?admin`)
  await username.waitFor()
  check(await page.getByRole('heading', { name: 'Sign in', exact: true }).count() === 1
    && await page.getByText('Username or email', { exact: true }).count() === 1,
    'shared admin presentation retains heading and username label without an admin client')
  await fill(); await password.press('Enter')
  await page.getByRole('alert').waitFor()
  check(await page.getByRole('alert').innerText() === 'Fixture refusal', 'admin shared form still presents caller refusal')
  await password.fill('')
  await capture('login-shared-admin')
  check(errors.length === 0, 'mounted states have no uncaught browser errors')
} finally {
  await context.close()
  await browser.close()
  await new Promise((resolve) => server.close(resolve))
}
done()
