// requires: browser
//
// uitask.mjs against hand-built pages on local servers, so every kind of
// error it claims to catch is proved caught, every fence proved to hold and
// every secret proved kept out of what it writes -- without a coordinator. A
// watcher that silently stopped hearing `pageerror` would report every task
// clean; this is what notices.

import { spawnSync } from 'node:child_process'
import { createServer } from 'node:http'
import { mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { report } from './harness.mjs'
import { FAULT_TEXT, NEVER_FAILS, driveUiTask, isCoordinator, originGuard } from './uitask.mjs'

const { check, done } = report()

// ---- the guard, as a pure function ---------------------------------------

const g = (o, env = {}) => originGuard(o, env)
check(g('http://localhost:18690').ok && !g('http://localhost:18690').readOnly, 'a throwaway 18xxx coordinator may be driven, writes and all')
check(g('http://LOCALHOST:18690/some/path').origin === 'http://localhost:18690', 'the origin is normalised: host case, path dropped')
check(!g('http://localhost:8088').ok, 'the live :8088 is refused with no flag')
check(g('http://localhost:8088').why.includes('DERATE_CHECK_LIVE=1'), 'and the refusal names the flag that changes it')
check(!g('http://localhost:18081').ok, 'the live node agent on :18081 is refused though it is 18xxx')
const live = g('http://localhost:8088', { DERATE_CHECK_LIVE: '1' })
check(live.ok && live.readOnly, 'with DERATE_CHECK_LIVE=1 the live coordinator is allowed, read-only')
check(!g('not a url').ok && !g('file:///etc').ok, 'an origin that is not an http(s) URL is refused')
check(!g('http://localhost').ok, 'a portless http origin is port 80, not 18xxx, and refused')
check(!g('http://10.0.0.5:18690').ok, 'an 18xxx port on another machine is refused for writing')
check(g('http://localhost:18690', { DERATE_CHECK_LIVE: '1' }).readOnly, 'DERATE_CHECK_LIVE=1 makes even a throwaway run read-only')

// The classes the faulttext probe looks for still exist, so a rename cannot
// quietly blind it; and so does Gone's marker.
const src = new URL('..', import.meta.url).pathname
const sources = []
const walk = (d) => {
  for (const e of readdirSync(d, { withFileTypes: true })) {
    if (e.isDirectory()) walk(join(d, e.name))
    else if (/\.(tsx|ts|css)$/.test(e.name)) sources.push(readFileSync(join(d, e.name), 'utf8'))
  }
}
walk(src)
const all = sources.join('\n')
// Whole class names: `mdl-failure-body` must not keep `mdl-failure` alive.
const hasClass = (name) => new RegExp(`(?<![\\w-])${name}(?![\\w-])`).test(all)
for (const cls of FAULT_TEXT.match(/\.[a-z-]+/g)) {
  check(hasClass(cls.slice(1)), `the faulttext class ${cls} still exists in src/`)
}
// What the probe masks in RevealModal, by the classes it renders.
const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')
check(read('../components/RevealModal.tsx').includes('className="card reveal"'), 'RevealModal still renders .card.reveal')
check(read('../components/Copyable.tsx').includes('className="cmd"'), 'Copyable still renders its text in .cmd')
// The skill's table says which kinds never fail; it must say what the code does.
const skill = readFileSync(new URL('../../../../../.omp/skills/derate-ui-test/SKILL.md', import.meta.url), 'utf8')
const saysNo = new Set([...skill.matchAll(/^\| ([^|]+) \| no \|/gm)].flatMap((m) => [...m[1].matchAll(/`([a-z]+)`/g)].map((k) => k[1])))
check([...NEVER_FAILS].sort().join() === [...saysNo].sort().join(), `SKILL.md's "Fails? no" kinds are NEVER_FAILS (${[...saysNo].sort()})`)
check(all.includes('data-gone'), 'shell/Gone.tsx still carries data-gone')

// ---- pages that fail on demand -------------------------------------------

const FAKE_KEY = 'derate-abcdefghij_' + 'K'.repeat(40)
const FAKE_KEY2 = 'derate-zyxwvutsrq_' + 'Q'.repeat(40)
const ADMIN_PW = 'admin-pw-Zq81x'
const add = (html) => `document.getElementById('root').insertAdjacentHTML('beforeend', '${html}')`
let posts = 0
let upgrades = 0
let otherPosts = 0

const other = createServer((req, res) => {
  if (req.method === 'POST') otherPosts += 1
  res.writeHead(500, { 'access-control-allow-origin': '*' })
  res.end('other')
})
await new Promise((r) => other.listen(0, '127.0.0.1', r))
const otherOrigin = `http://127.0.0.1:${other.address().port}`

const PAGE = `<!doctype html><html><head><title>fixture</title></head><body>
<div id="root"><h1>fixture</h1>
<label>Your password <input type="password" id="pw"></label>
<label>Name <input type="text" id="name"></label>
<button id="showpw" onclick="document.getElementById('pw').type = 'text'">show</button>
<button id="console" onclick="console.error('boom-console')">console</button>
<button id="throw" onclick="throw new Error('boom-uncaught')">throw</button>
<button id="fail" onclick="fetch('/api/fail')">fail</button>
<button id="unread" onclick="fetch('/api/unread', { credentials: 'omit' }).then(() => 1)">unread</button>
<button id="refused" onclick="fetch('http://127.0.0.1:1/nothing').catch(() => {})">refused</button>
<button id="alert" onclick="${add('<div role=alert>boom-alert</div>')}">alert</button>
<button id="fault" onclick="${add('<div style=&quot;color: var(--fault)&quot;>boom-fault</div>')}">fault</button>
<button id="secret" onclick="${add(`<p>${FAKE_KEY}</p>`)}">secret</button>
<button id="split" onclick="${add(`<code>${FAKE_KEY.slice(0, 20)}<b>${FAKE_KEY.slice(20)}</b></code>`)}">split</button>
<button id="attr" onclick="${add(`<a title=&quot;${FAKE_KEY}&quot;>t</a>`)}">attr</button>
<button id="reveal" onclick="${add(`<div class=&quot;card reveal&quot;><div class=&quot;cmd&quot;>${FAKE_KEY}</div></div>`)}">reveal</button>
<button id="both" onclick="${add(`<div class=&quot;card reveal&quot;><div class=&quot;cmd&quot;>${FAKE_KEY}</div></div><code>${FAKE_KEY.slice(0, 20)}<b>${FAKE_KEY.slice(20)}</b></code>`)}">both</button>
<button id="freeze" onclick="setTimeout(() => { for (;;) {} }, 50)">freeze</button>
<button id="siblings" onclick="${add(`<p><span>${FAKE_KEY.slice(0, 20)}</span><span>${FAKE_KEY.slice(20)}</span> and <code>${FAKE_KEY2}</code></p>`)}">siblings</button>
<button id="apppw" onclick="${add('<div class=&quot;card reveal&quot;><div class=&quot;cmd&quot;>app-pass-Xq7731</div></div>')}">apppw</button>
<button id="gone" onclick="${add('<div data-gone>x is no longer installed.</div>')}">gone</button>
<button id="blank" onclick="document.getElementById('root').innerHTML = ''">blank</button>
<button id="confirm" onclick="if (confirm('sure?')) ${add('<p>confirmed</p>')}">confirm</button>
<button id="slow" onclick="fetch('/api/slow')">slow</button>
<button id="away" onclick="history.pushState(null, '', '/elsewhere')">away</button>
<button id="post" onclick="fetch('/api/write', { method: 'POST' }).catch(() => {})">post</button>
<button id="postother" onclick="fetch('${otherOrigin}/x', { method: 'POST' }).catch(() => {})">postother</button>
<button id="ws" onclick="new WebSocket('ws://' + location.host + '/ws')">ws</button>
</div></body></html>`

const server = createServer((req, res) => {
  if (req.url === '/healthz') {
    res.writeHead(200, { 'content-type': 'application/json' })
    return res.end('{"ok":true,"started_at":1,"degraded_startup":[]}')
  }
  if (req.url === '/api/fail') {
    res.writeHead(500, { 'content-type': 'text/plain' })
    return res.end('kaput')
  }
  if (req.url === '/api/unread') {
    // Headers now, body never: a body read with no time limit hangs here.
    res.writeHead(401, { 'content-type': 'text/plain' })
    return res.write('partial')
  }
  if (req.url === '/api/slow') {
    setTimeout(() => {
      res.writeHead(500, { 'content-type': 'text/plain' })
      res.end('late')
    }, 2500)
    return
  }
  if (req.url === '/api/write') {
    if (req.method === 'POST' || req.method === 'DELETE') posts += 1
    res.writeHead(200)
    return res.end('{}')
  }
  res.writeHead(200, { 'content-type': 'text/html' })
  res.end(PAGE)
})
server.on('upgrade', (req, socket) => {
  upgrades += 1
  socket.destroy()
})
await new Promise((r) => server.listen(0, '127.0.0.1', r))
const port = server.address().port
const origin = `http://127.0.0.1:${port}`
const out = join(tmpdir(), `derate-uitask-check-${process.pid}`)
const dirs = []
const fast = (name, extra = {}) => {
  dirs.push(`${out}-${name}`)
  return { origin, out: `${out}-${name}`, settleMs: 1500, timeoutMs: 2000, quiet: true, password: ADMIN_PW, readOnly: false, ...extra }
}
const click = (id) => (p) => p.click(`#${id}`)
const textFiles = (dir) => readdirSync(dir).filter((f) => !f.endsWith('.png')).map((f) => readFileSync(join(dir, f), 'utf8')).join('\n')

// ---- every kind, one step each -------------------------------------------

let masked = 0
let pwMasked = 0
// A trailing slash and an upper-case host: the same origin, and its errors
// must still be `http`, not `offsite`.
const r = await driveUiTask('fixture', async (ui) => {
  await ui.goto('/')
  await ui.step('console error', click('console'))
  await ui.step('uncaught', click('throw'))
  await ui.step('a 500', click('fail'))
  await ui.step('a 401 whose body is never read', click('unread'))
  await ui.step('a refused request', click('refused'))
  await ui.step('a fault banner', click('alert'))
  await ui.step('the same fault banner again', click('alert'))
  await ui.step('nothing new', async () => {})
  await ui.step('fault-coloured text', click('fault'))
  await ui.step('a key on screen', click('secret'))
  await ui.step('count the masked elements', async (p) => {
    // `p`: the element the key went into (the password field is tagged too)
    masked = await p.locator('p[data-uitask-mask]').count()
  })
  await ui.goto('/')
  await ui.step('a key split across elements', click('split'))
  await ui.goto('/')
  await ui.step('a key in an attribute', click('attr'))
  await ui.goto('/')
  await ui.step('a key in the reveal', click('reveal'))
  await ui.goto('/')
  await ui.step('an app password in the reveal', click('apppw'))
  await ui.goto('/')
  await ui.step('type passwords', async (p) => {
    await p.fill('#pw', 'typed-pw-Kw42')
    await p.fill('#name', ADMIN_PW)
  })
  await ui.step('show the password', async (p) => {
    await p.click('#showpw')
    pwMasked = (await p.locator('#pw[data-uitask-mask]').count()) + (await p.locator('#name[data-uitask-mask]').count())
  })
  await ui.step('a confirm()', async (p) => {
    await p.click('#confirm')
    await p.getByText('confirmed').waitFor()
  })
  await ui.step('expected console error', click('console'), { expect: [/boom-console/] })
  await ui.step('an expectation that never happens', async () => {}, { expect: ['never-happens'] })
  await ui.step('an expectation that mutes everything', click('console'), { expect: [/.*/] })
}, fast('main', { origin: `http://127.0.0.1:${port}/` }))

const step = (res, label) => res.steps.find((s) => s.label === label)
const kinds = (res, label) => (step(res, label)?.events ?? []).map((e) => e.kind)
const events = (res, label) => step(res, label)?.events ?? []
const text = (res, label) => (step(res, label)?.events ?? []).map((e) => e.text).join('\n')

check(step(r, 'goto /')?.status === 'ok', `a clean load is ok (${step(r, 'goto /')?.status})`)
check(kinds(r, 'console error').includes('console') && text(r, 'console error').includes('boom-console'), 'console.error is caught as console')
check(kinds(r, 'uncaught').includes('uncaught') && text(r, 'uncaught').includes('boom-uncaught'), 'an uncaught throw is caught as uncaught')
check(kinds(r, 'a 500').includes('http') && /500 GET .*\/api\/fail -- kaput/.test(text(r, 'a 500')),
  'a 500 from the origin is http, with its body -- the origin given with a trailing slash')
check(kinds(r, 'a 401 whose body is never read').includes('http'), 'a 4xx whose body never arrives is still reported, and the run does not hang')
check(!kinds(r, 'a refused request').includes('http'), 'each error lands in the step that caused it, not the next one')
check(kinds(r, 'a refused request').includes('offsite'), `a refused request to another host is offsite (${kinds(r, 'a refused request')})`)
check(kinds(r, 'a fault banner').includes('alert') && text(r, 'a fault banner').includes('boom-alert'), 'a new role=alert is alert')
check(kinds(r, 'the same fault banner again').includes('alert'), 'the same error rendered again is reported again')
check(!kinds(r, 'nothing new').includes('alert'), 'and a banner that just stays up is not')
check(kinds(r, 'fault-coloured text').includes('faulttext') && step(r, 'fault-coloured text').status === 'ok',
  'new fault-coloured text is listed as faulttext, and does not fail the step')
check(kinds(r, 'a key on screen').includes('secret') && step(r, 'a key on screen').status === 'errors', 'a key on screen outside the reveal fails as secret')
check(masked === 1, `the one element holding the key is tagged for the screenshot mask (${masked})`)
check(kinds(r, 'a key split across elements').includes('secret'), 'a key split across elements is a secret')
check(kinds(r, 'a key in an attribute').includes('secret'), 'a key in an attribute is a secret')
check(kinds(r, 'a key in the reveal').includes('revealed') && step(r, 'a key in the reveal').status === 'ok',
  `a key inside RevealModal is noted, not failed (${step(r, 'a key in the reveal')?.status})`)
check(kinds(r, 'an app password in the reveal').includes('revealed'), 'an app password in RevealModal is noted as revealed')
check(kinds(r, 'a confirm()').includes('dialog') && step(r, 'a confirm()').status === 'ok', 'a confirm() is accepted and listed, so the action happens')
check(step(r, 'expected console error')?.status === 'ok' && step(r, 'expected console error').events.every((e) => e.expected),
  'expect: marks the error it matches as expected, and the step passes')
check(kinds(r, 'an expectation that never happens').includes('missing'), 'an expect that matched nothing fails the step as missing')
check(step(r, 'an expectation that mutes everything')?.status === 'failed', 'an expect that matches everything is refused')

const files = readdirSync(r.out)
check(files.includes('report.md') && files.includes('report.json'), 'report.md and report.json are written')
check(files.filter((f) => f.endsWith('.aria.yml')).length >= 20, 'every step that ran left an aria tree')
const written = textFiles(r.out)
check(!written.includes(FAKE_KEY), 'no text file written holds the key')
check(!written.includes(ADMIN_PW), 'nor the admin password, typed into a text field')
check(pwMasked === 2, `a password field made plain text, and a text field holding the admin password, stay masked (${pwMasked} of 2)`)
check(!written.includes('typed-pw-Kw42'), 'nor what was typed into a password field')
check(!written.includes('app-pass-Xq7731'), 'nor the app password RevealModal showed')

// ---- the rest of the kinds, on a page that ends badly ---------------------

const r2 = await driveUiTask('fixture-2', async (ui) => {
  await ui.goto('/')
  await ui.step('gone', click('gone'))
  await ui.goto('/')
  await ui.step('a slow 500', click('slow'))
  await ui.step('the step after it', async () => {})
  await ui.goto('/start')
  await ui.step('lands where it should', async () => {}, { landOn: '/start' })
  await ui.step('lands somewhere else', click('away'), { landOn: '/start' })
  await ui.goto('/')
  await ui.step('a write to another origin', click('postother'))
  await ui.step('blank', click('blank'))
  await ui.goto('/')
  await ui.step('a selector that never matches', click('nope'))
  await ui.step('after a failed step', click('console'))
}, fast('second'))

check(kinds(r2, 'gone').includes('gone'), 'a [data-gone] sheet is gone, whatever its text says')
check(!kinds(r2, 'a slow 500').includes('http') && /\/api\/slow.*\(request sent during step \d+\)/.test(text(r2, 'the step after it')),
  'a 500 answered after its step ended is filed under the next one, saying which step sent it')
check(step(r2, 'lands where it should')?.status === 'ok', 'a step that stays on its landOn path is ok')
check(kinds(r2, 'lands somewhere else').includes('redirected'), 'a step that ends on another path than landOn is redirected')
const off = await driveUiTask('fixture-off', async (ui) => ui.goto(`${otherOrigin}/`), fast('off'))
check(off.steps[0]?.status === 'failed' && /not this run's coordinator/.test(off.steps[0].events.map((e) => e.text).join()),
  'goto another origin is refused')
check(step(r2, 'a write to another origin')?.events.some((e) => e.kind === 'blocked') && otherPosts === 0,
  `a write to another origin is blocked even in a writable run (${otherPosts} reached it)`)
check(kinds(r2, 'blank').includes('blank'), 'an empty #root is blank')
check(step(r2, 'a selector that never matches')?.status === 'failed', 'a step whose action throws is failed, as threw')
check(step(r2, 'after a failed step')?.status === 'not run', 'every step after a failed one is not run, never passed')
check(r2.ok === false, 'a task with any of the above is not ok')
check(readFileSync(join(r2.out, 'report.md'), 'utf8').includes('not run'), 'the report says which steps did not run')

// ---- read-only: every way to write, blocked -------------------------------

const before = posts
const ro = await driveUiTask('fixture-live', async (ui) => {
  await ui.goto('/')
  await ui.step('a write from the page', click('post'))
  await ui.step('a write from node', () => fetch(`${origin}/api/write`, { method: 'POST' }).catch(() => {}))
  await ui.step('a write through the request API', async (p) => {
    await p.request.post(`${origin}/api/write`).catch(() => {})
    await ui.context.request.delete(`${origin}/api/write`).catch(() => {})
    await ui.context.request.fetch(`${origin}/api/write`, { method: 'PUT' }).catch(() => {})
  })
  await ui.step('a WebSocket', click('ws'))
  await ui.step('a read from node', async () => {
    const res = await fetch(`${origin}/api/write`)
    if (!res.ok) throw new Error(`GET answered ${res.status}`)
  })
}, fast('live', { readOnly: true }))
const blocked = (label) => (step(ro, label)?.events ?? []).filter((e) => e.kind === 'blocked').length
check(blocked('a write from the page') === 1, 'read-only: a POST from the page is blocked and recorded')
check(blocked('a write from node') === 1, 'read-only: a POST through node fetch is blocked and recorded')
check(blocked('a write through the request API') === 3, `read-only: the request API's post, delete and fetch(PUT) are blocked (${blocked('a write through the request API')})`)
check(blocked('a WebSocket') === 1 && upgrades === 0, `read-only: a WebSocket is blocked before it connects (${upgrades} upgrades)`)
check(step(ro, 'a read from node')?.status === 'ok', 'read-only: a GET still goes through')
check(posts === before, `read-only: the server saw no write (${posts - before})`)
check(ro.ok === false, 'a read-only run that tried to write is not ok')

// ---- options that make no sense fail their step, and never hang ----------

const opt = await driveUiTask('fixture-options', async (ui) => {
  await ui.goto('/')
  await ui.step('a bare RegExp expect', click('console'), { expect: /boom-console/ })
  await ui.step('a /g RegExp expect', click('console'), { expect: [/boom-console/g] })
  await ui.step('an expect that matches any line', click('console'), { expect: [/./] })
}, fast('options'))
check(step(opt, 'a bare RegExp expect')?.status === 'ok', 'a bare RegExp expect is taken as a list of one')
check(step(opt, 'a /g RegExp expect')?.status === 'ok', 'a /g RegExp expect matches like any other')
check(step(opt, 'an expect that matches any line')?.status === 'failed', 'an expect that matches any line is refused')
for (const broad of ['/', /\d/, 'secret', 'blocked', /leaked/]) {
  const r = await driveUiTask('fixture-broad', async (ui) => {
    await ui.goto('/')
    await ui.step('too broad', click('fail'), { expect: [broad] })
  }, fast('broad'))
  check(step(r, 'too broad')?.status === 'failed', `expect ${broad} is refused: it matches every line of a kind, or a secret/leak/block`)
}
const opt2 = await driveUiTask('fixture-options-2', async (ui) => {
  await ui.goto('/')
  await ui.step('a RegExp landOn', async () => {}, { landOn: /x/ })
}, fast('options2'))
check(step(opt2, 'a RegExp landOn')?.status === 'failed', 'a landOn that is not a path fails the step instead of hanging')
const hung = await driveUiTask('fixture-hung', async (ui) => {
  await ui.goto('/')
  await ui.step('never finishes', (p) => p.evaluate(() => new Promise(() => {})))
}, fast('hung', { stepMs: 1500 }))
check(step(hung, 'never finishes')?.status === 'failed' && text(hung, 'never finishes').includes('did not finish'), 'a step that never finishes fails at its deadline')
const frozen = await Promise.race([
  driveUiTask('fixture-frozen', async (ui) => {
    await ui.goto('/')
    await ui.step('freeze the page', async (p) => {
      await p.click('#freeze')
      await p.waitForTimeout(300)
    })
  }, fast('frozen', { stepMs: 3000 })),
  new Promise((res) => setTimeout(() => res(null), 60000)),
])
check(frozen && step(frozen, 'freeze the page')?.status === 'failed', 'a page whose main thread is stuck fails the step instead of hanging the run')

// ---- secrets in labels, beside a reveal ----------------------------------

const lab = await driveUiTask('fixture-labels', async (ui) => {
  await ui.goto('/')
  await ui.step(`type ${ADMIN_PW} and ${FAKE_KEY}`, async () => {})
  await ui.step('a reveal and a split key at once', click('both'))
}, fast('labels'))
check(!textFiles(lab.out).includes(ADMIN_PW) && !textFiles(lab.out).includes(FAKE_KEY), 'a label holding a secret is scrubbed in the report')
check(!readdirSync(lab.out).some((f) => f.includes(ADMIN_PW.toLowerCase())), 'and in the file names')
check(kinds(lab, 'a reveal and a split key at once').includes('secret'), 'a split key is a secret even beside a revealed one')
const sib = await driveUiTask('fixture-siblings', async (ui) => {
  await ui.goto('/')
  await ui.step('a key split across siblings beside a whole one', click('siblings'))
}, fast('siblings'))
check(events(sib, 'a key split across siblings beside a whole one').filter((e) => e.kind === 'secret').length >= 2, 'a key split across sibling elements is caught even when its parent holds another key')
const named = await driveUiTask(`revoke ${FAKE_KEY} as ${ADMIN_PW}`, async (ui) => ui.goto('/'), fast('named'))
check(!textFiles(named.out).includes(ADMIN_PW) && !textFiles(named.out).includes(FAKE_KEY), 'a task name holding a secret is scrubbed in the report')

// ---- concurrency, the tail, empty tasks, the output folder ----------------

const [c1, c2] = await Promise.all([
  driveUiTask('fixture-run-a', async (ui) => ui.goto('/'), fast('run-a')),
  driveUiTask('fixture-run-b', async (ui) => ui.goto('/'), fast('run-b')),
])
check([c1, c2].filter((x) => x.refused?.includes('await one run')).length === 1, 'two runs at once in one process: the second is refused')
const savedBrowser = process.env.DERATE_CHECK_BROWSER
process.env.DERATE_CHECK_BROWSER = '/bin/false'
const badLaunch = await driveUiTask('fixture-bad-browser', async (ui) => ui.goto('/'), fast('bad-browser')).catch((e) => e)
if (savedBrowser === undefined) delete process.env.DERATE_CHECK_BROWSER
else process.env.DERATE_CHECK_BROWSER = savedBrowser
const afterBad = await driveUiTask('fixture-after-bad-browser', async (ui) => ui.goto('/'), fast('after-bad'))
check(badLaunch && !afterBad.refused, 'a browser that fails to launch does not leave the run lock held')

const saved = process.env.DERATE_CHECK_UI_OUT
process.env.DERATE_CHECK_UI_OUT = `${out}-shared`
dirs.push(`${out}-shared`)
const long = 'create a key, check it is listed, then revoke it and check it is gone'
const t1 = await driveUiTask(long, async (ui) => ui.goto('/'), { ...fast('x'), out: undefined })
const t2 = await driveUiTask(`${long} -- cleanup`, async (ui) => ui.goto('/'), { ...fast('x'), out: undefined })
if (saved === undefined) delete process.env.DERATE_CHECK_UI_OUT
else process.env.DERATE_CHECK_UI_OUT = saved
check(t1.out !== t2.out && existsSync(join(t1.out, 'report.md')) && existsSync(join(t2.out, 'report.md')),
  'tasks sharing DERATE_CHECK_UI_OUT each get a folder, so a clean-up task keeps the real report')

const ro2 = await driveUiTask('fixture-default', async (ui) => {
  await ui.goto('/')
  await ui.step('a write with no readOnly given', click('post'))
}, { ...fast('default'), readOnly: undefined })
check(ro2.readOnly && kinds(ro2, 'a write with no readOnly given').includes('blocked'), 'driveUiTask is read-only unless told otherwise')

const routed = await driveUiTask('fixture-route', async (ui) => {
  await ui.goto('/')
  await ui.step('a route of my own', (p) => p.route('**/*', (r) => r.continue()))
  await ui.step('a context route', async () => ui.context.unrouteAll())
}, fast('route', { readOnly: true }))
check(step(routed, 'a route of my own')?.status === 'failed' && text(routed, 'a route of my own').includes('disabled in a read-only run'),
  'read-only: a route the script adds is refused, since it would run before the fence')

check(await isCoordinator(origin), 'a server answering /healthz as derate does is a coordinator')
check(!(await isCoordinator(otherOrigin)), 'and one that does not is not, so the admin password is never sent to it')


const conc = await driveUiTask('fixture-concurrent', async (ui) => {
  await ui.goto('/')
  await Promise.all([ui.step('a', async () => {}), ui.step('b', async () => {})])
}, fast('concurrent'))
check(conc.steps.some((s) => s.label === 'task script' && s.events.some((e) => e.text.includes('await each step'))),
  'two steps at once are refused, naming the fix')

const tail = await driveUiTask('fixture-tail', async (ui) => {
  await ui.goto('/')
  await ui.step('a slow 500 last', click('slow'))
}, fast('tail'))
const after = tail.steps.find((s) => s.label === 'after the last step')
check(after?.status === 'errors' && after.events.some((e) => e.kind === 'http'), 'a 500 that arrives after the last step is reported, as one more step')

const empty = await driveUiTask('fixture-empty', async () => {}, fast('empty'))
check(empty.ok === false, 'a task that ran no steps is not ok')

const precious = `${out}-precious`
dirs.push(precious)
mkdirSync(precious, { recursive: true })
writeFileSync(join(precious, 'my-task.mjs'), 'keep me')
const refused = await driveUiTask('fixture-out', async (ui) => ui.goto('/'), { ...fast('unused'), out: precious })
check(refused.refused && existsSync(join(precious, 'my-task.mjs')), 'an output folder uitask did not make is refused, and left alone')
const again = await driveUiTask('fixture-again', async (ui) => ui.goto('/'), { ...fast('again') })
const twice = await driveUiTask('fixture-again', async (ui) => ui.goto('/'), { ...fast('again2'), out: again.out })
check(twice.ok && !existsSync(join(again.out, '02-goto.png')) && existsSync(join(again.out, '01-goto.png')), 'its own folder is cleared and reused')

// runUiTask never exits the process: a refusal sets the exit code, and the
// script goes on -- so a second task in the same script runs. In a child
// pinned to the live default, whatever this run's own origin is.
const child = spawnSync(process.execPath, ['--input-type=module', '-e', `
  const { runUiTask } = await import(${JSON.stringify(new URL('./uitask.mjs', import.meta.url).href)})
  const r = await runUiTask('live-refused', async () => {})
  console.log('SECOND', JSON.stringify(r.refused ?? null), process.exitCode)
`], { env: { ...process.env, DERATE_CHECK_ORIGIN: 'http://localhost:8088', DERATE_CHECK_LIVE: '' }, encoding: 'utf8' })
check(/SECOND ".*not a throwaway.*" 1/.test(child.stdout), `runUiTask refuses the live origin, sets the exit code and returns (${child.stdout.trim()})`)
check(child.status === 1, `and the process exits 1 on its own (${child.status})`)

server.close()
other.close()
for (const d of dirs) if (!process.env.KEEP) rmSync(d, { recursive: true, force: true })
done()
