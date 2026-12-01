import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './apps.ts')
const R = await load(import.meta.url, '../../api/redact.ts')
const { check, done } = report()

const fitModel = { name: 'qwen', ok: true, reason: null, note: null, context: 131072, kinds: ['local'] }
const unfit = {
  name: 'llama',
  ok: false,
  reason: 'llama was launched without a tool-call parser.',
  note: null,
  context: 131072,
  kinds: ['local'],
}
const base = {
  id: 'hermes', title: 'Hermes Agent', publisher: '', licence: '', blurb: '',
  category: 'agent', tags: ['memory'], links: {}, version: { tested: '0.23.5', date: null },
  icon_url: null, screenshots: [], has_readme: true, has_changelog: false,
  image: 'x:1', arch: ['arm64'], ui_port: 9119, ui_path: '/', source: 'builtin', overrides: false,
  editable: false, needs: { tools: true, min_context: 64000 }, has_login: true, installable: true,
  orphan: false, refusal: null, state: 'absent', state_label: 'Not installed', state_detail: null, installed: null,
  job: null, models: [fitModel, unfit],
}
const installed = {
  model: 'qwen', key_id: 'k1', key_name: 'app: Hermes Agent', key_expires_at: 2_000_000_000,
  key_status: 'active', installed_at: 1, installed_by: 'admin', login_user: 'derate',
}
const job = (over) => ({ action: 'install', running: true, step: 'pull', message: 'Pulling…', error: null, started_at: 1, finished_at: null, ...over })
const on = (state, label, over = {}) => ({ ...base, installed, state, state_label: label, ...over })

// ── The one lamp ───────────────────────────────────────────────────────────
const lamp = (s, i, stale) => JSON.stringify(M.lampOf(s, i, stale))
check(lamp('running', true) === '{"signal":"live","hollow":false}', 'running is live')
check(lamp('restarting', true) === '{"signal":"warn","hollow":false}', 'restarting is warn')
check(lamp('absent', false) === '{"signal":"idle","hollow":false}', 'not installed is filled idle, never hollow')
check(lamp('exited', true) === '{"signal":"idle","hollow":false}', 'stopped is filled idle')
check(lamp('absent', true) === '{"signal":"fault","hollow":false}', 'installed with the container missing is a fault')
check(lamp('dead', true) === '{"signal":"fault","hollow":false}', 'dead is a fault')
check(M.lampOf('running', true, true).hollow, 'hollow is reserved for a stale reading')

// ── Not installed ──────────────────────────────────────────────────────────
let v = M.viewOf(base, 'qwen')
check(v.state === 'empty' && v.can.install && !v.can.open, 'fit model: empty, Install on, Open off')
check(v.label === 'Not installed', 'the label is the server state_label')
v = M.viewOf(base, 'llama')
check(v.state === 'refused' && !v.can.install && v.sentence === unfit.reason, 'refused keeps Install off, sentence verbatim')
v = M.viewOf(base, '')
check(v.state === 'empty' && !v.can.install, 'no model picked: Install off')
v = M.viewOf({ ...base, models: [] }, '')
check(v.state === 'empty' && /Nothing is served/.test(v.sentence), 'no models served says so')
const unfit2 = { ...unfit, name: 'gemma', reason: 'gemma serves 8,192 tokens of context.' }
v = M.viewOf({ ...base, models: [unfit, unfit2] }, 'llama')
check(v.state === 'refused' && !v.can.install, 'no fit model anywhere: refused')
check(
  JSON.stringify(v.reasons) === JSON.stringify([`llama: ${unfit.reason}`, `gemma: ${unfit2.reason}`]),
  'every unfit model says why, "<name>: <reason>"',
)
check(M.viewOf(base, 'llama').reasons.length === 0, 'with a fit model elsewhere only the picked reason shows')
v = M.viewOf({ ...base, installable: false, refusal: 'Built for amd64 only.' }, 'qwen')
check(v.state === 'unavailable' && !v.can.install && v.sentence === 'Built for amd64 only.', 'arch refusal blocks install')
v = M.viewOf(base, 'qwen', false)
check(v.state === 'unavailable' && !v.can.install, 'no docker: nothing installs')

// ── Jobs ───────────────────────────────────────────────────────────────────
v = M.viewOf({ ...base, job: job() }, 'qwen')
check(v.state === 'working' && !v.can.install && v.lamp.signal === 'warn', 'installing disables Install')
check(v.label === 'Installing…' && v.sentence === 'Pulling…', 'installing label and step')
v = M.viewOf(on('running', 'Running', { job: job({ action: 'model' }) }), 'qwen')
check(v.state === 'working' && !v.can.open && !v.can.remove, 'a job on an installed app freezes every button')
v = M.viewOf({ ...base, job: job({ running: false, error: 'Port 9119 is in use.' }) }, 'qwen')
check(v.state === 'failed' && v.can.install && v.sentence === 'Port 9119 is in use.', 'failed install: error verbatim, Install again')

// ── Installed ──────────────────────────────────────────────────────────────
v = M.viewOf(on('running', 'Running'), 'qwen')
check(v.state === 'running' && v.can.open && v.can.stop && !v.can.start && v.lamp.signal === 'live', 'running: Open and Stop')
check(v.label === 'Running', 'running label from the server')
check(!v.can.changeModel, 'change model off while the picked model is the installed one')
check(v.can.password && v.can.rotate && v.can.remove, 'running: password, key, remove')
check(!M.viewOf(on('running', 'Running', { has_login: false }), 'qwen').can.password, 'no login: no password reset')
v = M.viewOf(on('running', 'Running', { models: [fitModel, { ...fitModel, name: 'other' }] }), 'other')
check(v.can.changeModel, 'a different fit model enables Change model')
check(!M.viewOf(on('running', 'Running'), 'llama').can.changeModel, 'an unfit model never enables Change model')
v = M.viewOf(on('exited', 'Stopped', { state_detail: 'Exited (0) 2 minutes ago' }), 'qwen')
check(v.state === 'stopped' && v.can.start && !v.can.open && !v.can.stop, 'stopped: Start, no Open')
check(v.lamp.signal === 'idle' && !v.lamp.hollow, 'stopped lamp is filled idle')
v = M.viewOf(on('absent', 'Container missing'), 'qwen')
check(v.state === 'failed' && v.can.remove && !v.can.open && /container is gone/.test(v.sentence), 'container missing: Remove only')
check(v.lamp.signal === 'fault', 'container missing is a fault on the card too')
v = M.viewOf(on('running', 'Running', { job: job({ running: false, action: 'model', error: 'pull failed' }) }), 'qwen')
check(v.state === 'running' && v.sentence === 'pull failed', 'a failed model change shows over a running app')

// ── An installed app whose definition no longer loads ──────────────────────
const orphanOf = (state) => on(state, 'Running', { orphan: true, title: 'hermes', models: [], refusal: 'derate/apps/hermes/app.yaml no longer loads.' })
v = M.viewOf(orphanOf('running'), '')
check(v.state === 'failed' && v.lamp.signal === 'fault', 'orphan: fault lamp')
check(v.sentence === 'derate/apps/hermes/app.yaml no longer loads.', 'orphan: the refusal verbatim')
check(
  v.can.stop && v.can.remove && !v.can.start && !v.can.open && !v.can.changeModel && !v.can.password && !v.can.rotate && !v.can.install,
  'orphan running: Stop and Remove only',
)
v = M.viewOf(orphanOf('exited'), '')
check(v.can.start && v.can.remove && !v.can.stop && !v.can.open, 'orphan stopped: Start and Remove only')
check(!M.viewOf(orphanOf('exited'), '', false).can.start, 'orphan with no docker: no Start')

// ── The reveal: the password survives the scrubber ─────────────────────────
// installApp / resetAppPassword go through the ordinary scrubbed req(); a
// KEY_LIKE change that started masking `password_once` would put '***' in the
// one-time reveal, so it fails here instead.
const scrubbed = R.scrub({ started: true, login: { user: 'derate', password_once: 'abc-XYZ_123' } })
check(scrubbed.login.password_once === 'abc-XYZ_123' && scrubbed.login.user === 'derate', 'scrub() leaves login.password_once intact')

// ── Open: never on the host that holds the session cookie, when avoidable ──
const http = (hostname) => ({ hostname, protocol: 'http:' })
let o = M.openUrl(base, http('localhost'))
check(o.url === 'http://127.0.0.1:9119/' && !o.sharesSignIn, 'localhost swaps to 127.0.0.1')
o = M.openUrl(base, http('127.0.0.1'))
check(o.url === 'http://localhost:9119/' && !o.sharesSignIn, '127.0.0.1 swaps to localhost')
o = M.openUrl(base, http('spark-01'), ['spark-01', '192.168.1.20'])
check(o.url === 'http://192.168.1.20:9119/' && !o.sharesSignIn, 'came in by name: open by address')
o = M.openUrl(base, http('192.168.1.20'), ['192.168.1.20', 'spark-01'])
check(o.url === 'http://spark-01:9119/' && !o.sharesSignIn, 'came in by address: open by name')
o = M.openUrl(base, http('SPARK-01'), ['spark-01'])
check(o.url === 'http://SPARK-01:9119/' && o.sharesSignIn, 'no other identity on http: same host, and it says so')
o = M.openUrl(base, { hostname: 'derate.ts.net', protocol: 'https:' }, [])
check(!o.sharesSignIn, 'over https the session cookie does not go to a plain-http app')
check(M.openUrl(base, http('::1')).url === 'http://[::1]:9119/', 'ipv6 host is bracketed')
check(M.sharedSignInWarning('Hermes Agent').includes('sends this page\'s sign-in to Hermes Agent'), 'the warning names the app')

// ── The catalog's filter row ───────────────────────────────────────────────
const order = ['agent', 'chat', 'workflow', 'search', 'coding', 'data', 'voice', 'other']
const cat = (id, category, extra = {}) => ({ id, title: id, publisher: '', blurb: '', category, tags: [], ...extra })
const grid = [
  cat('hermes', 'agent', { title: 'Hermes Agent', publisher: 'Nous Research', tags: ['memory', 'tools'] }),
  cat('webui', 'chat', { title: 'Open WebUI', blurb: 'Chat with documents.' }),
  cat('n8n', 'workflow'),
  cat('flow', 'workflow'),
  cat('odd', 'robotics'),
]
check(JSON.stringify(M.categoriesPresent(order, grid)) === '["agent","chat","workflow","robotics"]', 'chips: server order, only categories in use, unknown ones last')
check(M.categoriesPresent(order, []).length === 0, 'no apps, no chips')
check(M.filterApps(grid, 'workflow', '').map((a) => a.id).join() === 'n8n,flow', 'a category keeps the catalog order')
check(M.filterApps(grid, null, 'NOUS').map((a) => a.id).join() === 'hermes', 'search is case-insensitive over the publisher')
check(M.filterApps(grid, null, 'tools memory').map((a) => a.id).join() === 'hermes', 'every word must match, tags count')
check(M.filterApps(grid, null, 'documents chat').map((a) => a.id).join() === 'webui', 'blurb and category are searched')
check(M.filterApps(grid, 'chat', 'hermes').length === 0, 'category and search both apply')
check(M.filterApps(grid, null, '   ').length === grid.length, 'a blank query filters nothing')
check(M.SEARCH_FROM === 7, 'search appears past six apps')
check(M.versionPill('0.23.5') === 'v0.23.5' && M.versionPill('v1') === 'v1' && M.versionPill(null) === null, 'version pill adds the v once')

// ── Key line and errors ────────────────────────────────────────────────────
check(M.keyLine(installed, 1_000).startsWith('expires in '), 'key expiry is relative, from keys/rows.ts')
check(M.keyLine(installed, 2_100_000_000).includes('ago') && M.keyLine(installed, 2_100_000_000).endsWith('Renew key'), 'expired key')
check(M.keyLine({ ...installed, key_status: 'missing' }, 1).startsWith('deleted'), 'missing key')
const err = Object.assign(new Error('Port 9119 is in use.'), {
  body: JSON.stringify({ error: { message: 'Port 9119 is in use.', type: 'x', param: null, code: 'refused', problems: ['a', 'Port 9119 is in use.'] } }),
})
check(JSON.stringify(M.errorLines(err)) === JSON.stringify(['Port 9119 is in use.', 'a']), 'the envelope: message then problems, deduped')
check(M.errorLines(new Error('boom'))[0] === 'boom', 'plain error falls back to its message')
done()
