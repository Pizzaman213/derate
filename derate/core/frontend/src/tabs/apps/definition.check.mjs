import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './definition.ts')
const { check, done } = report()

// What GET /api/apps states as `defaults`; the form restates none of it.
const defaults = { ui_path: '/', arch: ['arm64', 'amd64'], key: { rpm: 600, max_concurrent: 32, expiry_days: 365 } }
const categories = ['agent', 'chat', 'workflow', 'search', 'coding', 'data', 'voice', 'other']
const blank = M.blankForm(defaults, categories)
check(blank.category === 'other', 'a new app is filed under other until somebody chooses')
check(M.blankForm(defaults, ['agent']).category === 'agent' && M.blankForm(defaults).category === '', 'no other: the first category, or none')
check(blank.rpm === '600' && blank.maxConcurrent === '32' && blank.expiryDays === '365', 'key defaults come from the server')
check(M.blankForm({ ...defaults, arch: ['amd64'], key: { rpm: 9, max_concurrent: 2, expiry_days: 30 } }).rpm === '9', 'a different server default is followed')
check(!M.blankForm({ ...defaults, arch: ['amd64'] }).arm64, 'arch default followed')
check(M.EXPIRY_DAYS.join(',') === '1,10,20,30,50,100,365', 'expiry choices are KEY_EXPIRY_DAYS')
const d0 = M.toDraft(blank)
check(d0.env.length === 2 && d0.env[0].kind === 'base_url' && d0.env[1].kind === 'api_key', 'blank form carries URL and key rows')
check(d0.env.every((r) => r.value === ''), 'placeholder rows send no value')
check(d0.ready === null && d0.login === null && d0.data === null, 'empty optional fields are null')
check(JSON.stringify(d0.arch) === '["arm64","amd64"]', 'both arches by default')

const draft = {
  id: 'open-webui', title: 'Open WebUI', publisher: 'Open WebUI', licence: 'BSD-3',
  blurb: 'Chat.', image: 'ghcr.io/open-webui/open-webui:v0.6.5', arch: ['arm64'], ui_port: 3000, ui_path: '/',
  data: '/app/backend/data', command: ['serve', '--port', '3000'],
  env: [
    { name: 'PORT', kind: 'fixed', value: '3000' },
    { name: 'OPENAI_API_BASE_URL', kind: 'base_url', value: '' },
    { name: 'OPENAI_API_KEY', kind: 'api_key', value: '' },
  ],
  needs: { tools: true, min_context: 32000 },
  login: { user_env: 'U', password_env: 'P', reset: true },
  files: [{ path: 'config.yaml', content: 'model: "{{model}}"\n' }],
  ready: { path: '/health', status: [200, 401] },
  key: { rpm: 600, max_concurrent: 32, expiry_days: 365 },
  category: 'chat',
  tags: ['documents', 'rag'],
  links: { homepage: 'https://openwebui.com', docs: '', source: 'https://github.com/open-webui/open-webui' },
  version: { tested: '0.6.5', date: '2026-11-30' },
  screenshots: [{ file: '01-chat.png', caption: 'A chat' }, { file: '02-docs.png', caption: '' }],
}
const round = M.toDraft(M.fromDraft(draft))
check(JSON.stringify(round) === JSON.stringify(draft), 'draft -> form -> draft is the identity')

const f = M.fromDraft(draft)
check(f.port === '3000' && f.minContext === '32000' && f.readyStatus === '200, 401', 'numbers become their text')
check(f.arm64 && !f.amd64, 'arch ticks follow the draft')
check(M.fromDraft({ ...draft, arch: [] }).amd64, 'an unstated arch shows both ticked')
check(
  M.fromDraft({ ...draft, login: { user_env: 'U', password_env: 'P', reset: false } }).loginReset === false &&
    M.toDraft({ ...M.fromDraft(draft), loginReset: false }).login.reset === false,
  'reset: false survives both directions',
)

const typed = { ...blank, port: '80x', env: [{ name: 'A', kind: 'fixed', value: 'v' }, { name: '  ', kind: 'fixed', value: 'z' }] }
const d1 = M.toDraft(typed)
check(d1.ui_port === 0, 'a half-typed port is sent as 0 for the server to refuse, never guessed')
check(d1.env.length === 1, 'a row with no name is dropped')
check(M.toDraft({ ...blank, env: [{ name: 'K', kind: 'model', value: 'stale' }] }).env[0].value === '', 'a placeholder row drops its stale text')

const f2 = M.fromDraft(draft)
check(f2.tags === 'documents, rag' && f2.homepage === 'https://openwebui.com' && f2.docs === '', 'tags and links become their text')
check(f2.versionTested === '0.6.5' && f2.screenshots.length === 2, 'version and existing screenshots come through')
check(JSON.stringify(M.tagList(' Agent, tools ,agent,, ')) === '["agent","tools"]', 'tags: trimmed, lower-cased, once each')
check(JSON.stringify(M.toDraft({ ...f2, tags: 'A, b' }).tags) === '["a","b"]', 'typed tags reach the draft as a list')
check(M.toDraft({ ...f2, homepage: '  ' }).links.homepage === '', 'a blank link is "" (absent)')

// ── Reorder and media prechecks (media.ts) ─────────────────────────────────
const X = await load(import.meta.url, './media.ts')
// What GET /api/apps states as `media_limits`; the browser restates none of it.
const L = {
  icon_types: ['image/png', 'image/svg+xml', 'image/webp', 'image/jpeg'], icon_max_bytes: 256 * 1024,
  icon_min_px: 128, icon_max_px: 1024,
  screenshot_types: ['image/png', 'image/webp', 'image/jpeg'], screenshot_max_bytes: 1024 * 1024,
  screenshot_min_width: 800, screenshot_max_width: 3840, screenshot_max_height: 2400, max_screenshots: 6,
}
check(JSON.stringify(X.moveItem(['a', 'b', 'c'], 1, -1)) === '["b","a","c"]', 'move up')
check(JSON.stringify(X.moveItem(['a', 'b', 'c'], 1, 1)) === '["a","c","b"]', 'move down')
check(JSON.stringify(X.moveItem(['a', 'b'], 0, -1)) === '["a","b"]', 'the first cannot move up')
const img = (over) => ({ name: 'x.png', type: 'image/png', size: 10_000, width: 512, height: 512, ...over })
const icon = (over) => X.mediaProblem('icon', img(over), L)
const shot = (over) => X.mediaProblem('screenshot', img({ width: 1440, height: 900, ...over }), L)
check(icon({}) === null, 'a square 512px png icon is fine')
check(/square/.test(icon({ width: 512, height: 256 })), 'an icon must be square')
check(/at least 128px/.test(icon({ width: 64, height: 64 })), 'an icon must be 128px')
check(/at most 1024px/.test(icon({ width: 2048, height: 2048 })), 'an icon is at most 1024px a side')
check(/256 KiB/.test(icon({ size: 300 * 1024 })), 'an icon is at most 256 KiB')
check(icon({ type: 'image/svg+xml', width: null, height: null }) === null, 'an svg with no size is the server\'s to judge')
check(/must be png, webp, jpeg/.test(shot({ type: 'image/svg+xml' })), 'a screenshot cannot be svg')
check(/640px wide; a screenshot must be at least 800px/.test(shot({ width: 640, height: 400 })), 'a screenshot is 800px wide')
check(/at most 3840x2400/.test(shot({ width: 5120, height: 2880 })), 'a screenshot is at most 3840 wide')
check(/at most 3840x2400/.test(shot({ width: 1440, height: 3000 })), 'a screenshot is at most 2400 tall')
check(shot({ size: 900 * 1024 }) === null, 'a 1440x900 shot under 1 MiB is fine')
check(/1024 KiB/.test(shot({ size: 2 * 1024 * 1024 })), 'a screenshot is at most 1 MiB')
check(X.mediaProblem('icon', img({ width: 64, height: 64 }), { ...L, icon_min_px: 32 }) === null, 'the limits come from the server, not the browser')
check(/128 to 1024 px/.test(X.mediaHint('icon', L)) && /3840 px wide/.test(X.mediaHint('screenshot', L)), 'hints say the server\'s numbers')

// ── The screenshot order PUT (media.ts orderFor) ──────────────────────────
const order = (w, sv) => JSON.stringify(X.orderFor(w, sv))
check(order(['b', 'a'], ['a', 'b']) === '["b","a"]', 'a reorder names every file once, in the form\'s order')
check(order(['a', 'b'], ['a', 'b']) === 'null', 'the server\'s own order sends nothing')
check(order(['c', 'a'], ['a', 'b', 'c']) === '["c","a","b"]', 'a file the form does not name (delete not landed) keeps its place at the end')
check(order(['x', 'a', 'a'], ['a']) === 'null', 'names the server does not list, and repeats, are dropped')

check(M.slug('Open WebUI') === 'open-webui', 'slug')
check(M.slug('  2 Fast!! ') === 'fast', 'slug starts with a letter')
check(M.importUrlProblem('http://x/app.yaml') !== null, 'http import refused before sending')
check(M.importUrlProblem('https://github.com/o/r/blob/main/app.yaml') === null, 'https link accepted')
check(M.importUrlProblem('') !== null, 'empty link refused')
done()
