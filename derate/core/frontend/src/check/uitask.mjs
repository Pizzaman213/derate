// Drive the real UI through a task, and write down everything that went wrong
// on the way.
//
// `shell/screens.check.mjs` loads every screen once and asserts it rendered.
// It never USES one: nothing clicked "Create key", nothing filled the plan
// form, so a 500 behind a button, an uncaught throw in a submit handler or a
// fault banner that only appears after an action was invisible to every gate.
// This is that missing half. A task script -- written by an agent, for one
// task, usually in its scratchpad -- calls runUiTask() and drives the page one
// labelled step at a time; every step ends with a screenshot, the page's
// accessibility tree, and the errors that happened during it. The page-level
// kinds (console, uncaught, http, failed, offsite) are check/pagewatch.mjs's;
// the rest are read off the main page after each step:
//
//   alert      a new visible [role="alert"] / [data-tone="fault"], or one
//              whose text changed; also window.alert()
//   faulttext  new text styled var(--fault) outside any alert -- several
//              action errors render only so (listed, never failed: some
//              fault-coloured text is a status, not an error)
//   blank      #root has no height or no content
//   gone       a sheet whose subject is gone (shell/Gone.tsx, [data-gone])
//   redirected the step ended on another path than it asked for
//   secret     a derate- key on screen anywhere but RevealModal
//   revealed   what RevealModal shows (a key, an app password): listed, masked
//   dialog     a confirm()/prompt() the run answered (accepted unless
//              ui.dialogs = 'dismiss'); listed, never failed
//   blocked    a write a fence refused; `leaked`, one that got past them
//   threw      the step itself failed: a selector never matched, a timeout,
//              a step that never finished, an option that makes no sense
//   missing    an `expect` matched nothing
//
// A request's error is filed under the step running when it is answered; if
// that is not the step that sent it, the line says which one did. Whatever
// arrives after the last step is reported as one more step.
//
// Fences. A run may write only to a coordinator on this machine (loopback) on
// an 18xxx port that answers /healthz as derate does -- a throwaway one, like
// the testbed's :18690 -- and only to it: a write to any other origin is
// blocked. DERATE_CHECK_LIVE=1 allows any coordinator READ-ONLY: writes from
// the page, from Playwright's request API, over a WebSocket and through node's
// fetch are blocked, the script cannot add routes of its own (they would run
// before the fence), and a write that reaches a server anyway is `leaked`. Not
// covered: the one login POST before the run, auth.mjs's rawFetch, a request
// context the script makes itself, node's fetch between two runs, node:http
// and child processes. The fences stop accidents; a task script still runs
// with your shell's power.
//
// Secrets. Report text, labels, report.json and the aria trees have every
// derate- key scrubbed (api/redact.ts), and every password the run knows of --
// the admin's, each password field's value, what RevealModal showed -- replaced
// by ***. Those elements are masked in the screenshots. Known secrets are never
// handed to a page on another origin.
//
// The skill that teaches it is .omp/skills/derate-ui-test/SKILL.md; the proof
// that each kind above is caught is uitask.check.mjs, next to this file.

import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { chromium } from 'playwright-core'
import { findBrowser } from './browser.mjs'
import { ORIGIN, PASSWORD, methodOf, originOf, urlOf } from './env.mjs'
import { load } from './harness.mjs'
import { FREEZE_CSS, watchPage } from './pagewatch.mjs'

const routes = await load(import.meta.url, '../state/routes.ts')
const redact = await load(import.meta.url, '../api/redact.ts')
/** api/redact.ts's KEY_PATTERN without its `g`, so `.test()` keeps no state. */
const KEY = new RegExp(redact.KEY_PATTERN.source)

/** Kinds that are listed and never fail the task. SKILL.md's table must say
 *  the same; uitask.check.mjs holds them together. */
export const NEVER_FAILS = new Set(['offsite', 'revealed', 'faulttext', 'dialog'])

/** Fault-coloured text that is not an alert: inline `var(--fault)` and the
 *  classes that style an error so. uitask.check.mjs fails if one is renamed. */
export const FAULT_TEXT =
  '[style*="var(--fault)"], .setup-fault, .mdl-error, .mdl-failure, .mdl-fault, .mdl-hrow-error'

/** 18xxx ports that are NOT throwaway on this box: the live node agent. */
const LIVE_18XXX = new Set([18081])
const LOOPBACK = new Set(['localhost', '127.0.0.1', '[::1]'])

const isWrite = (method) => method !== 'GET' && method !== 'HEAD'
/** How long the page gets to answer the probe after a step. */
const PROBE_MS = 10000
/** `promise`, or a rejection with `why` after `ms`. */
const within = (ms, promise, why) => {
  let timer
  const late = new Promise((_, no) => {
    timer = setTimeout(() => no(new Error(why)), ms)
  })
  return Promise.race([promise, late]).finally(() => clearTimeout(timer))
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 48) || 'step'
/** A matcher, tested without the state a `g`/`y` regex carries between calls. */
const matches = (m, line) => (m instanceof RegExp ? new RegExp(m.source, m.flags.replace(/[gy]/g, '')).test(line) : line.includes(m))

/** May a task run against `origin`, and may it write?
 *  @returns {{ ok: boolean, readOnly: boolean, origin: string|null, why: string }} */
export function originGuard(origin, env = process.env) {
  const home = originOf(origin)
  if (!home || !/^https?:/.test(home)) return { ok: false, readOnly: true, origin: null, why: `DERATE_CHECK_ORIGIN=${origin} is not an http(s) URL` }
  const u = new URL(home)
  const port = Number(u.port || (u.protocol === 'https:' ? 443 : 80))
  if (env.DERATE_CHECK_LIVE === '1') {
    return { ok: true, readOnly: true, origin: home, why: `${home} with DERATE_CHECK_LIVE=1: read-only` }
  }
  if (port >= 18000 && port <= 18999 && !LIVE_18XXX.has(port) && LOOPBACK.has(u.hostname)) {
    return { ok: true, readOnly: false, origin: home, why: `${home} is a throwaway 18xxx coordinator on this machine` }
  }
  const what = LIVE_18XXX.has(port) ? 'the live node agent' : !LOOPBACK.has(u.hostname) ? 'not on this machine' : 'not 18xxx'
  return {
    ok: false,
    readOnly: true,
    origin: home,
    why:
      `${home} is not a throwaway coordinator (${what}). ` +
      'Bring one up (.omp/skills/derate-testbed/testbed.sh up) and point DERATE_CHECK_ORIGIN at it, ' +
      'or set DERATE_CHECK_LIVE=1 to look at this one read-only.',
  }
}

/** Does `origin` answer /healthz the way a derate coordinator does? Asked
 *  before the login, so a mistyped port never receives the admin password. */
export async function isCoordinator(origin, fetchImpl = globalThis.fetch) {
  try {
    const res = await fetchImpl(`${origin}/healthz`, { signal: AbortSignal.timeout(5000) })
    const body = await res.json()
    return res.ok && body?.ok === true && 'started_at' in body && 'degraded_startup' in body
  } catch {
    return false
  }
}

/** Where a run writes: `opts.out`, else a new <task>-XXXXXX folder under
 *  $DERATE_CHECK_UI_OUT or ~/.cache/derate-ui -- new every run, so a
 *  clean-up task never clears the real task's report, however alike their
 *  names. `name` arrives scrubbed. */
function outFor(name, opts) {
  if (opts.out) return opts.out
  const base = process.env.DERATE_CHECK_UI_OUT ?? join(homedir(), '.cache', 'derate-ui')
  mkdirSync(base, { recursive: true, mode: 0o700 })
  return mkdtempSync(join(base, `${slug(name)}-`))
}

/** The output folder, emptied -- but only one this helper made, or an empty
 *  one. Anything else is refused: `out` is a path a person typed, and
 *  `rm -rf` of the wrong one is not a test result. */
function prepareOut(out) {
  const MARK = '.uitask-out'
  if (existsSync(out)) {
    const entries = readdirSync(out)
    if (entries.length && !entries.includes(MARK)) {
      throw new Error(`${out} is not empty and was not made by uitask: refusing to clear it. Pick another DERATE_CHECK_UI_OUT.`)
    }
    for (const e of entries) rmSync(join(out, e), { recursive: true, force: true })
  } else {
    mkdirSync(out, { recursive: true, mode: 0o700 })
  }
  writeFileSync(join(out, MARK), 'made by derate/core/frontend/src/check/uitask.mjs\n')
}

/** Events, the secrets they must never carry, and the steps they belong to. */
function createRecorder() {
  const events = []
  const secrets = new Set()
  let seen = 0
  return {
    scrub(text) {
      // Playwright colours its call logs; a report is read as text.
      let s = redact.scrub(String(text)).replace(/\x1b\[[0-9;]*m/g, '')
      for (const x of secrets) if (x.length >= 4) s = s.split(x).join('***')
      return s
    },
    remember: (s) => s && secrets.add(String(s)),
    known: () => [...secrets].filter((x) => x.length >= 4),
    record: (kind, text, from = null) => events.push({ kind, text: String(text), from }),
    /** The events since the last drain, marked with the step that sent their
     *  request when that is not step `n`. */
    drain(n) {
      const mine = events.slice(seen)
      seen = events.length
      for (const e of mine) {
        if (e.from && e.from !== n) e.text += `   (request sent during step ${e.from})`
        delete e.from
      }
      return mine
    },
  }
}

/** In-flight requests, counted -- `waitForLoadState('networkidle')` resolves
 *  at once when the page reached that state before, so after a click it waited
 *  for nothing and the click's own 500 was filed under the next step. */
function trackIdle(context) {
  let inflight = 0
  let lastChange = Date.now()
  let running = 0
  const sentIn = new WeakMap()
  const moved = (d) => {
    inflight += d
    lastChange = Date.now()
  }
  context.on('request', (req) => {
    sentIn.set(req, running)
    moved(1)
  })
  context.on('requestfinished', () => moved(-1))
  context.on('requestfailed', () => moved(-1))
  return {
    sentIn,
    setRunning: (n) => (running = n),
    /** True once nothing was in flight for 500 ms; false if not within `ms`. */
    async settle(ms) {
      const end = Date.now() + ms
      await sleep(100) // a click's request starts after the click resolves
      while (Date.now() < end) {
        if (inflight <= 0 && Date.now() - lastChange >= 500) return true
        await sleep(50)
      }
      return false
    },
  }
}

const ROUTING = ['route', 'unroute', 'unrouteAll', 'routeWebSocket', 'routeFromHAR']

/** Block what this run may not write. Read-only: every write, anywhere.
 *  Otherwise: every write to an origin that is not this run's. Returns
 *  `lockPage(page)` for each page that opens, and the undo for the one global
 *  it touches, node's fetch. */
async function installFences(context, { origin, readOnly, record }) {
  const refuse = (url) => readOnly || originOf(url) !== origin
  const why = readOnly ? 'read-only run' : 'not this run\'s coordinator'
  await context.route('**/*', (route) => {
    const r = route.request()
    if (isWrite(r.method()) && refuse(r.url())) {
      record('blocked', `${r.method()} ${r.url()} (${why})`)
      return route.abort('blockedbyclient')
    }
    return route.continue()
  })
  // A WebSocket opens with a GET and then writes frames -- the node shell is one.
  await context.routeWebSocket(/.*/, (ws) => {
    if (refuse(ws.url().replace(/^ws/, 'http'))) {
      record('blocked', `WebSocket ${ws.url()} (${why})`)
      return ws.close()
    }
    ws.connectToServer()
  })
  // Playwright's own request API carries the session cookie and is not routed.
  const api = context.request
  const guard = (method, fn) => (url, options = {}) => {
    const m = (method ?? options.method ?? (typeof url === 'object' ? url.method() : 'GET')).toUpperCase()
    const target = new URL(typeof url === 'object' ? url.url() : url, origin).href
    if (isWrite(m) && refuse(target)) {
      record('blocked', `${m} ${target} (request API; ${why})`)
      return Promise.reject(new Error(`uitask: ${m} ${target} blocked -- ${why}`))
    }
    return fn(url, options)
  }
  for (const m of ['post', 'put', 'patch', 'delete']) api[m] = guard(m, api[m].bind(api))
  api.fetch = guard(null, api.fetch.bind(api))
  // node's fetch -- this wraps auth.mjs's wrapper, which adds the cookie.
  const before = globalThis.fetch
  globalThis.fetch = (input, init = {}) => {
    const m = methodOf(input, init)
    if (isWrite(m) && refuse(urlOf(input))) {
      record('blocked', `${m} ${urlOf(input)} (node fetch; ${why})`)
      return Promise.reject(new Error(`uitask: ${m} ${urlOf(input)} blocked -- ${why}`))
    }
    return before(input, init)
  }
  // A route the script adds runs before the context's, so in a read-only run
  // routing is closed, and a write that reaches a server anyway is named.
  const lock = (target) => {
    for (const fn of ROUTING) {
      target[fn] = () => {
        throw new Error(`${fn}() is disabled in a read-only run: a route of your own would run before the write fence`)
      }
    }
  }
  if (readOnly) {
    lock(context)
    context.on('requestfinished', (req) => {
      if (isWrite(req.method())) record('leaked', `${req.method()} ${req.url()} reached the server in a read-only run`)
    })
  }
  return {
    lockPage: (page) => readOnly && lock(page),
    restore: () => {
      globalThis.fetch = before
    },
  }
}

/** Everything the page knows that a listener cannot see. Runs in the page.
 *  Tags what it finds: data-uitask-mask (masked in the screenshot),
 *  data-uitask-seen (an alert already reported, with the text it had). */
function probe({ keySource, faultSelector, known }) {
  const key = new RegExp(keySource)
  const shown = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
  const root = document.getElementById('root')
  // New elements, or ones whose text changed -- so a banner that stays up is
  // reported once, and the same error rendered again is reported again.
  const fresh = (sel, skip) =>
    [...document.querySelectorAll(sel)]
      .filter((el) => shown(el) && !el.parentElement?.closest(sel) && !(skip && el.closest(skip)))
      .map((el) => {
        const text = (el.innerText || '').trim().slice(0, 300)
        const was = el.getAttribute('data-uitask-seen')
        el.setAttribute('data-uitask-seen', text)
        return was === text ? '' : text
      })
      .filter(Boolean)
  const alertSel = '[role="alert"], [data-tone="fault"]'
  const mask = (el) => el?.setAttribute('data-uitask-mask', '')

  const keys = []
  const hold = (el, text) => {
    mask(el)
    keys.push({ text, revealed: !!el?.closest('.card.reveal') })
  }
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  for (let n = walk.nextNode(); n; n = walk.nextNode()) if (key.test(n.nodeValue)) hold(n.parentElement, n.nodeValue)
  for (const el of document.querySelectorAll('input, textarea')) if (key.test(el.value)) hold(el, el.value)
  // Attributes a person can see or copy: a tooltip, a link, an image's alt.
  for (const name of ['title', 'href', 'alt', 'aria-label', 'placeholder', 'src']) {
    for (const el of document.body.querySelectorAll(`[${name}]`)) {
      if (key.test(el.getAttribute(name))) hold(el, `${name}="${el.getAttribute(name)}"`)
    }
  }
  // Split across elements (<code>derate-…<b>…</b></code>, or sibling spans):
  // an element whose text holds more keys than its children and its own text
  // nodes account for holds one that spans them.
  const all = new RegExp(keySource, 'g')
  const count = (t) => (t || '').match(all)?.length ?? 0
  for (const el of document.body.querySelectorAll('*')) {
    const whole = count(el.innerText)
    if (!whole) continue
    let parts = 0
    for (const c of el.childNodes) parts += count(c.nodeType === 3 ? c.nodeValue : c.innerText)
    if (whole > parts) hold(el, el.innerText)
  }
  // What RevealModal shows is a secret whatever its shape (an app password is
  // not a derate- key), and so is every password field's value.
  const revealed = [...document.querySelectorAll('.card.reveal .cmd, .card.reveal code')].map((el) => {
    mask(el)
    return (el.innerText || '').trim()
  })
  const passwords = [...document.querySelectorAll('input[type="password"], input[data-uitask-mask]')].map((el) => el.value).filter(Boolean)
  // Anything showing a secret the run already knows (the admin password in a
  // plain text field) is masked too.
  const holds = (t) => known.some((k) => t && t.includes(k))
  for (const el of document.querySelectorAll('input, textarea')) if (holds(el.value)) mask(el)
  const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  for (let n = texts.nextNode(); n; n = texts.nextNode()) if (holds(n.nodeValue)) mask(n.parentElement)

  return {
    url: location.href,
    blank: !root || root.getBoundingClientRect().height === 0 || root.innerHTML.trim() === '',
    alerts: fresh(alertSel),
    faults: fresh(faultSelector, alertSel),
    gone: [...document.querySelectorAll('[data-gone]')].some(shown),
    keys,
    revealed: revealed.filter(Boolean),
    passwords,
  }
}

/** A step's options, checked -- a bad one fails the step that passed it. */
/** One plausible line of each failing kind. An `expect` may name an error of
 *  one kind; one that matches lines of two kinds, or a secret, a leak or a
 *  blocked write -- never an outcome to expect -- mutes more than it names. */
const SAMPLES = {
  console: 'console: x',
  uncaught: 'uncaught: Error: x\n    at y (http://127.0.0.1:1/a.js:1:2)',
  http: 'http: 500 GET http://127.0.0.1:1/api/x?y=1 -- {"error":{}}',
  failed: 'failed: GET http://127.0.0.1:1/api/x -- net::ERR_FAILED',
  alert: 'alert: x',
  blank: 'blank: #root is empty at http://127.0.0.1:1/',
  gone: 'gone: a sheet says its subject is gone (Gone) at http://127.0.0.1:1/',
  redirected: 'redirected: asked for /a, ended on /b',
  threw: 'threw: x',
  secret: 'secret: ***',
  leaked: 'leaked: POST http://127.0.0.1:1/api/x reached the server in a read-only run',
  blocked: 'blocked: POST http://127.0.0.1:1/api/x (read-only run)',
}
const NEVER_EXPECTED = ['secret', 'leaked', 'blocked']

function stepOptions({ expect = [], landOn = null } = {}) {
  const list = Array.isArray(expect) ? expect : [expect]
  for (const m of list) {
    if (!(m instanceof RegExp) && (typeof m !== 'string' || !m)) throw new Error(`expect ${String(m)}: give a non-empty string or a RegExp`)
    const hit = Object.keys(SAMPLES).filter((kind) => matches(m, SAMPLES[kind]))
    const never = hit.filter((k) => NEVER_EXPECTED.includes(k))
    if (never.length) throw new Error(`expect ${m} would mark a ${never[0]} as expected; that is never the outcome under test`)
    if (hit.length > 1) throw new Error(`expect ${m} matches any ${hit.join('/')} line; name the error you mean`)
  }
  if (landOn !== null && typeof landOn !== 'string') throw new Error(`landOn ${String(landOn)}: give a path string`)
  return { expect: list, landOn }
}

/** Turn what the probe saw into events. */
function recordState(state, { record, rec, landOn }) {
  for (const p of [...state.passwords, ...state.revealed]) rec.remember(p)
  const at = new URL(state.url).pathname
  if (landOn && !(at === landOn || at.startsWith(landOn.endsWith('/') ? landOn : `${landOn}/`))) {
    record('redirected', `asked for ${landOn}, ended on ${at}`)
  }
  if (state.blank) record('blank', `#root is empty at ${state.url}`)
  if (state.gone) record('gone', `a sheet says its subject is gone (Gone) at ${state.url}`)
  for (const a of state.alerts) record('alert', a)
  for (const f of state.faults) record('faulttext', f)
  for (const k of state.keys) record(k.revealed ? 'revealed' : 'secret', k.text)
  for (const r of state.revealed) if (!KEY.test(r)) record('revealed', 'RevealModal shows a secret (masked)')
}

/** Mark expected events, add the missing ones, and name the step's status. */
function classify(mine, expect, threw) {
  const lines = mine.map((e) => `${e.kind}: ${e.text}`)
  for (const [i, e] of mine.entries()) e.expected = expect.some((m) => matches(m, lines[i]))
  for (const m of expect.filter((m) => !lines.some((l) => matches(m, l)))) {
    mine.push({ kind: 'missing', text: `expected ${m} did not happen`, expected: false })
  }
  const bad = mine.filter((e) => !e.expected && !NEVER_FAILS.has(e.kind))
  return threw ? 'failed' : bad.length ? 'errors' : 'ok'
}

/**
 * Run one UI task against $DERATE_CHECK_ORIGIN, logged in as the check admin,
 * behind the guard. Sets process.exitCode to 1 when it fails (never back to 0),
 * so a script may run several tasks and still exit with the verdict.
 *
 * @param {string} name  names the output folder and the report
 * @param {(ui: object) => Promise<void>} task
 * @param {{ out?: string, settleMs?: number, timeoutMs?: number, stepMs?: number, quiet?: boolean }} [opts]
 */
export async function runUiTask(name, task, opts = {}) {
  const guard = originGuard(ORIGIN)
  if (!guard.ok) return refusal(name, guard.why, opts)
  if (!(await isCoordinator(guard.origin))) {
    return refusal(name, `${guard.origin} does not answer /healthz as a derate coordinator; check DERATE_CHECK_ORIGIN`, opts)
  }
  // Imported here, not at the top: auth.mjs logs in as a side effect of
  // being imported, and it must not do that before the guard has run.
  const auth = await import('./auth.mjs')
  if (!auth.sessionCookie) {
    return refusal(name, 'no admin session: set DERATE_CHECK_ADMIN_USER and DERATE_CHECK_ADMIN_PASSWORD_FILE (or _PASSWORD) for this coordinator', opts)
  }
  const result = await driveUiTask(name, task, {
    ...opts,
    origin: guard.origin,
    readOnly: guard.readOnly,
    cookie: auth.sessionCookie,
    password: PASSWORD,
  })
  if (!result.ok) process.exitCode = 1
  return result
}

function refusal(name, why, opts) {
  if (!opts.quiet) console.error(`ui task ${name} refused: ${why}`)
  process.exitCode = 1
  return { name, ok: false, refused: why, steps: [] }
}

let active = null

/**
 * The run itself, with no guard and no login: runUiTask's body, and the
 * entry uitask.check.mjs drives its fixture pages through. Read-only unless
 * `readOnly: false` is passed. A task script calls runUiTask.
 */
export async function driveUiTask(name, task, opts) {
  // node's fetch is one global, fenced per run: two runs at once would
  // restore each other's fence in the wrong order.
  if (active) return refusal(name, `run "${active}" is still going in this process: await one run before starting the next`, opts)
  const origin = originOf(opts.origin)
  const readOnly = opts.readOnly !== false
  const rec = createRecorder()
  rec.remember(opts.password)
  name = rec.scrub(name)
  const out = outFor(name, opts)
  try {
    prepareOut(out)
  } catch (e) {
    return refusal(name, e.message, opts)
  }
  const browser = findBrowser()
  if (!browser.path) return refusal(name, `no browser: ${browser.why}`, opts)

  active = name
  let engine = null
  let fences = { restore() {} }
  const steps = []
  try {
    engine = await chromium.launch({ executablePath: browser.path })
    const context = await engine.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce', colorScheme: 'dark' })
    if (opts.cookie) await context.addCookies([opts.cookie])
    await context.addInitScript((css) => {
      // The particle field never goes idle; frozen on every document, so each
      // screenshot is of a screen rather than of an animation mid-stride.
      document.addEventListener('DOMContentLoaded', () => {
        const s = document.createElement('style')
        s.textContent = css
        document.head.appendChild(s)
      })
      // A password field is tagged the moment it exists, so the tag -- and
      // the screenshot mask -- outlives a "Show password" that makes it text.
      const tag = () => {
        for (const el of document.querySelectorAll('input[type="password"]:not([data-uitask-mask])')) el.setAttribute('data-uitask-mask', '')
      }
      new MutationObserver(tag).observe(document, { subtree: true, childList: true, attributes: true, attributeFilter: ['type'] })
    }, FREEZE_CSS)
    const idle = trackIdle(context)
    const record = (kind, text, req = null) => rec.record(kind, text, req ? idle.sentIn.get(req) : null)
    fences = await installFences(context, { origin, readOnly, record })

    const ui = {
      origin,
      readOnly,
      out,
      routes,
      password: opts.password ?? '',
      /** 'accept' (default) or 'dismiss' for confirm(); `promptText` answers prompt(). */
      dialogs: 'accept',
      promptText: '',
    }
    const pending = []
    context.on('page', (p) => {
      p.setDefaultTimeout(opts.timeoutMs ?? 15000)
      fences.lockPage(p)
      pending.push(watchPage(p, { origin, record, scrub: rec.scrub }).pending)
      p.on('dialog', (d) => {
        // alert() tells the user something; confirm()/prompt() ask. An answer
        // nobody chose (Playwright's default is dismiss) made the action
        // silently not happen.
        if (d.type() === 'alert') record('alert', `alert(): ${d.message()}`)
        else record('dialog', `${d.type()}("${d.message()}") -- ${ui.dialogs === 'dismiss' ? 'dismissed' : 'accepted'}`)
        return ui.dialogs === 'dismiss' ? d.dismiss() : d.accept(ui.promptText)
      })
    })
    const page = await context.newPage()
    Object.assign(ui, { page, context })

    const settleMs = opts.settleMs ?? 5000
    const stepMs = opts.stepMs ?? 60000
    const bodies = () => Promise.allSettled(pending.flatMap((p) => p.splice(0)))
    let stopped = null
    let busy = null

    async function step(label, fn = async () => {}, options = {}) {
      if (busy) throw new Error(`ui.step('${label}') started while step ${busy} runs: await each step`)
      const n = steps.length + 1
      if (stopped) {
        steps.push({ n, label, status: 'not run', why: `step ${stopped} failed`, events: [] })
        return
      }
      busy = n
      try {
        idle.setRunning(n)
        const base = `${String(n).padStart(2, '0')}-${slug(rec.scrub(label))}`
        let threw = null
        let checked = { expect: [], landOn: null }
        try {
          checked = stepOptions(options)
          await within(stepMs, fn(page), `the step did not finish within ${stepMs / 1000} s`)
        } catch (e) {
          threw = e
        }
        const settled = await idle.settle(settleMs)
        await bodies()

        // The step's own failure first: it is what the reader needs.
        if (threw) record('threw', threw.message.split('\n=====')[0])
        let state = null
        try {
          // A page on another origin (an outbound link) gets no secrets to look for.
          const known = originOf(page.url()) === origin ? rec.known() : []
          state = await within(PROBE_MS, page.evaluate(probe, { keySource: KEY.source, faultSelector: FAULT_TEXT, known }),
            `the page did not answer within ${PROBE_MS / 1000} s -- its main thread is stuck (an endless loop in a render or effect?)`)
        } catch (e) {
          record('threw', `the page could not be read after the step: ${e.message}`)
          threw ??= e
        }
        if (state) recordState(state, { record, rec, landOn: checked.landOn })

        const shot = `${base}.png`
        const aria = `${base}.aria.yml`
        try {
          await page.screenshot({ path: join(out, shot), mask: [page.locator('[data-uitask-mask], input[type="password"]')] })
        } catch (e) {
          record('threw', `screenshot failed: ${e.message}`)
        }
        try {
          writeFileSync(join(out, aria), rec.scrub(await page.locator('body').ariaSnapshot()) + '\n', { mode: 0o600 })
        } catch (e) {
          record('threw', `accessibility tree failed: ${e.message}`)
        }
        const mine = rec.drain(n)
        const status = classify(mine, checked.expect, threw)
        steps.push({ n, label, status, url: state ? state.url : null, settled, shot, aria, events: mine })
        if (threw) stopped = n
      } finally {
        busy = null
      }
    }

    Object.assign(ui, {
      step,
      /** Navigate, as a step. `target` is a path ('/usage/keys'), a URL on
       *  this origin, or Route fields ({ dest: 'usage', sub: 'keys' }). */
      goto(target, stepOpts = {}) {
        const url = typeof target === 'string'
          ? new URL(target, origin).href
          : `${origin}${routes.href({ ...routes.parse('/'), ...target })}`
        const path = new URL(url).pathname
        // '/' is answered with the default screen, so it may land anywhere.
        const landOn = stepOpts.landOn ?? (path !== '/' ? path : null)
        return step(`goto ${url.startsWith(origin) ? url.slice(origin.length) || '/' : url}`, async (p) => {
          if (originOf(url) !== origin) throw new Error(`goto ${url}: not this run's coordinator (${origin})`)
          await p.goto(url, { waitUntil: 'domcontentloaded' })
        }, { ...stepOpts, landOn })
      },
      /** A step that only records: a screenshot and an aria tree to read. */
      look: (label = 'look', stepOpts) => step(label, async () => {}, stepOpts),
    })

    let taskThrew = null
    try {
      await task(ui)
    } catch (e) {
      taskThrew = e
    }
    while (busy) await sleep(50) // a step the task did not await
    if (taskThrew) {
      // The task's own code threw between steps (an assertion it made itself).
      steps.push({ n: steps.length + 1, label: 'task script', status: 'failed', events: [{ kind: 'threw', text: taskThrew.stack ?? taskThrew.message, expected: false }] })
    } else if (!stopped && steps.length) {
      // Whatever was still in flight when the last step ended.
      const n = steps.length + 1
      idle.setRunning(n)
      await idle.settle(settleMs)
      await bodies()
      const late = rec.drain(n)
      if (late.length) steps.push({ n, label: 'after the last step', status: classify(late, [], null), events: late })
    }
  } finally {
    fences.restore()
    await engine?.close().catch(() => {})
    active = null
  }
  return writeReport({ name, origin, readOnly, chromium: browser.why, out, steps }, rec, opts)
}

/** Scrubbed at the end, so a password learned at step 5 is gone from step 2's
 *  text too; then report.json, report.md and (unless quiet) stdout. */
function writeReport(result, rec, opts) {
  for (const s of result.steps) {
    s.label = rec.scrub(s.label)
    if (s.url) s.url = rec.scrub(s.url)
    for (const e of s.events) e.text = rec.scrub(e.text)
  }
  result.ok = result.steps.length > 0 && result.steps.every((s) => s.status === 'ok')
  writeFileSync(join(result.out, 'report.json'), JSON.stringify(result, null, 2) + '\n', { mode: 0o600 })
  const md = renderReport(result)
  writeFileSync(join(result.out, 'report.md'), md, { mode: 0o600 })
  if (!opts.quiet) console.log(md)
  return result
}

const MARK = { ok: 'ok  ', errors: 'ERR ', failed: 'FAIL', 'not run': '--  ' }

function renderReport(r) {
  const counts = r.steps.reduce((a, s) => ({ ...a, [s.status]: (a[s.status] ?? 0) + 1 }), {})
  const verdict = r.steps.length === 0
    ? 'FAIL -- the task ran no steps; nothing was checked'
    : r.ok
      ? `PASS -- ${r.steps.length} step(s), no unexpected errors`
      : `FAIL -- ${Object.entries(counts).filter(([k]) => k !== 'ok').map(([k, v]) => `${v} ${k}`).join(', ')}`
  const lines = [
    `# ui task: ${r.name}`,
    '',
    `origin   ${r.origin}${r.readOnly ? '   (READ-ONLY: writes blocked)' : ''}`,
    `chromium ${r.chromium}`,
    `files    ${r.out}`,
    `result   ${verdict}`,
    '',
  ]
  for (const s of r.steps) {
    lines.push(`${MARK[s.status]} ${String(s.n).padStart(2, '0')} ${s.label}${s.shot ? `   [${s.shot}]` : ''}`)
    if (s.status === 'not run') lines.push(`       not run: ${s.why}`)
    if (s.url) lines.push(`       at ${s.url}${s.settled === false ? '   (network still busy when the step ended)' : ''}`)
    for (const e of s.events) {
      const tag = e.expected ? 'expected ' : NEVER_FAILS.has(e.kind) ? 'note     ' : ''
      lines.push(`       ${tag}${e.kind.padEnd(9)} ${e.text.split('\n').join('\n                 ')}`)
    }
  }
  return lines.join('\n') + '\n'
}
