#!/usr/bin/env node
// Screenshots of a running app, for its catalog folder's screenshots/.
//
//   node scripts/app-shots.mjs --url http://127.0.0.1:9119 --out derate/apps/hermes/screenshots \
//       [--paths /,/chat] [--user derate --password-env HERMES_PASSWORD] \
//       [--width 1440 --height 900] [--wait 1500]
//
// `python3 -m backend.serving.apps shots` shells out to exactly this
// interface, so the flags are a contract: change them together.
//
// For each path, in order, it writes <out>/0<i>-<slug>.png at the viewport
// (01-home.png, 02-chat.png, ...), prints each file it wrote, and exits
// non-zero on the first page that does not load. It drives the Chromium the
// UI checks already use (src/check/browser.mjs) and downloads nothing.
//
// The password is read from the environment variable --password-env names,
// never from argv: an argument is visible to anyone who can list processes.
// And it is only ever offered to the --url origin: HTTP credentials are scoped
// to it, and a sign-in form is filled only while the page is still on it, so
// an app that redirects elsewhere is not handed the password.
//
// Exit codes: 0 every page captured; 1 a page did not load (or its sign-in was
// refused); 2 usage (bad flags, the password variable unset); 3 no Chromium.

import { mkdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { chromium } from 'playwright-core'
import { findBrowser } from '../src/check/browser.mjs'

const USAGE = `usage: app-shots.mjs --url <base> --out <dir> [--paths /,/chat] [--user U --password-env VAR]
                    [--width 1440] [--height 900] [--wait ms]`

export function parse(argv) {
  const opts = { paths: ['/'], width: 1440, height: 900, wait: 1500 }
  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i]
    const value = argv[i + 1]
    const take = () => {
      if (value === undefined || value.startsWith('--')) throw new Error(`${flag} needs a value`)
      i++
      return value
    }
    switch (flag) {
      case '--url': opts.url = take(); break
      case '--out': opts.out = take(); break
      case '--paths': opts.paths = take().split(',').map((p) => p.trim()).filter(Boolean); break
      case '--user': opts.user = take(); break
      case '--password-env': opts.passwordEnv = take(); break
      case '--width': opts.width = Number(take()); break
      case '--height': opts.height = Number(take()); break
      case '--wait': opts.wait = Number(take()); break
      case '-h':
      case '--help': console.log(USAGE); process.exit(0)
      // eslint-disable-next-line no-fallthrough
      default: throw new Error(`unknown argument ${flag}`)
    }
  }
  if (!opts.url || !opts.out) throw new Error('--url and --out are required')
  if (!/^https?:\/\//.test(opts.url)) throw new Error(`--url must start with http:// or https://, not ${opts.url}`)
  for (const [k, v] of [['--width', opts.width], ['--height', opts.height], ['--wait', opts.wait]]) {
    if (!Number.isInteger(v) || v < 0) throw new Error(`${k} must be a whole number, not ${v}`)
  }
  if (opts.paths.length > 9) throw new Error('at most 9 paths (the files are numbered 01..09)')
  // A path, never a place: "//host/x" is a scheme-relative URL and would send
  // the browser -- and the password -- to another host.
  for (const p of opts.paths) {
    if (!p.startsWith('/') || p.startsWith('//') || p.includes('\\')) {
      throw new Error(`--paths entries are paths on --url, such as /chat; not ${p}`)
    }
    if (new URL(p, opts.url).origin !== new URL(opts.url).origin) {
      throw new Error(`--paths entry ${p} leaves ${new URL(opts.url).origin}`)
    }
  }
  if (opts.passwordEnv && !opts.user) throw new Error('--password-env needs --user')
  return opts
}

/** "/" -> "home", "/chat/sessions?x=1" -> "chat-sessions": a file-name-safe word. */
export function slugOf(path) {
  const s = path.split(/[?#]/)[0].replace(/[^A-Za-z0-9]+/g, '-').replace(/^-+|-+$/g, '').toLowerCase()
  return s || 'home'
}

/** An app's own sign-in page (Hermes redirects to /login rather than asking
 *  for HTTP auth): fill the first password field and the text field before it,
 *  submit, and load `url` again. Only while the page is still on --url's
 *  origin -- a form somewhere else is not this app's, and gets nothing. */
export async function signIn(page, credentials, url, origin) {
  const here = new URL(page.url()).origin
  if (here !== origin) throw new Error(`${url} sent the browser to ${here}; not signing in there`)
  const form = page.locator('form:has(input[type=password])').first()
  await form.locator('input[type=text], input[type=email], input:not([type])').first().fill(credentials.username)
  await form.locator('input[type=password]').first().fill(credentials.password)
  await form.locator('input[type=password]').press('Enter')
  // The app navigates itself after a sign-in; a goto issued while that is in
  // flight is aborted, so wait for the form to be gone first.
  await page
    .waitForFunction(() => !document.querySelector('input[type=password]'), null, { timeout: 15_000 })
    .catch(() => {})
  await page.waitForLoadState('networkidle')
  const res = await page.goto(url, { waitUntil: 'networkidle', timeout: 30_000 })
  if ((await page.locator('input[type=password]').count()) > 0) throw new Error(`${url}: the sign-in was refused`)
  return res
}

async function main() {
  let opts
  try {
    opts = parse(process.argv.slice(2))
  } catch (e) {
    console.error(`app-shots: ${e.message}\n${USAGE}`)
    process.exit(2)
  }
  let credentials
  if (opts.user) {
    const password = opts.passwordEnv ? process.env[opts.passwordEnv] : ''
    if (opts.passwordEnv && password === undefined) {
      console.error(`app-shots: $${opts.passwordEnv} is not set`)
      process.exit(2)
    }
    credentials = { username: opts.user, password: password ?? '' }
  }
  const browser = findBrowser()
  if (!browser.path) {
    console.error(`app-shots: no Chromium to drive (${browser.why}); set DERATE_CHECK_BROWSER`)
    process.exit(3)
  }

  const out = resolve(opts.out)
  mkdirSync(out, { recursive: true })
  const engine = await chromium.launch({ executablePath: browser.path })
  let failed = false
  try {
    const context = await engine.newContext({
      viewport: { width: opts.width, height: opts.height },
      deviceScaleFactor: 1,
    })
    const page = await context.newPage()
    const origin = new URL(opts.url).origin
    for (const [i, path] of opts.paths.entries()) {
      const url = new URL(path, opts.url).toString()
      const file = join(out, `0${i + 1}-${slugOf(path)}.png`)
      try {
        let res = await page.goto(url, { waitUntil: 'networkidle', timeout: 30_000 })
        // HTTP auth only when the page asks for it: sent up front, a header
        // some apps' sign-in pages abort on (Hermes did). Scoped to --url's
        // origin, so a redirect elsewhere is never sent it.
        if (credentials && res && res.status() === 401) {
          await context.setHTTPCredentials({ ...credentials, origin })
          res = await page.goto(url, { waitUntil: 'networkidle', timeout: 30_000 })
        }
        if (credentials && (await page.locator('input[type=password]').count()) > 0) {
          res = await signIn(page, credentials, url, origin)
        }
        if (!res || !res.ok()) throw new Error(`${url} answered ${res ? res.status() : 'nothing'}`)
        if (opts.wait) await page.waitForTimeout(opts.wait)
        await page.screenshot({ path: file, fullPage: false })
        console.log(file)
      } catch (e) {
        console.error(`app-shots: ${e.message.split('\n')[0]}`)
        failed = true
        break
      }
    }
  } finally {
    await engine.close()
  }
  process.exit(failed ? 1 : 0)
}

// Run only when executed, so src/check/app-shots.check.mjs can import parse
// and slugOf without launching anything.
if (import.meta.url === `file://${process.argv[1]}`) await main()
