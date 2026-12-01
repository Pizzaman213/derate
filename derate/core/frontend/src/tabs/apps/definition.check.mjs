import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './definition.ts')
const { check, done } = report()

// What GET /api/apps states as `defaults`; the form restates none of it.
const defaults = { ui_path: '/', arch: ['arm64', 'amd64'], key: { rpm: 600, max_concurrent: 32, expiry_days: 365 } }
const blank = M.blankForm(defaults)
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
  id: 'open-webui', title: 'Open WebUI', publisher: 'Open WebUI', licence: 'BSD-3', homepage: 'https://x',
  blurb: 'Chat.', image: 'ghcr.io/open-webui/open-webui:v0.6.5', arch: ['arm64'], ui_port: 3000, ui_path: '/',
  data: '/app/backend/data', command: ['serve', '--port', '3000'],
  env: [
    { name: 'PORT', kind: 'fixed', value: '3000' },
    { name: 'OPENAI_API_BASE_URL', kind: 'base_url', value: '' },
    { name: 'OPENAI_API_KEY', kind: 'api_key', value: '' },
  ],
  needs: { tools: true, min_context: 32000 },
  login: { user_env: 'U', password_env: 'P' },
  files: [{ path: 'config.yaml', content: 'model: "{{model}}"\n' }],
  ready: { path: '/health', status: [200, 401] },
  key: { rpm: 600, max_concurrent: 32, expiry_days: 365 },
}
const round = M.toDraft(M.fromDraft(draft))
check(JSON.stringify(round) === JSON.stringify(draft), 'draft -> form -> draft is the identity')

const f = M.fromDraft(draft)
check(f.port === '3000' && f.minContext === '32000' && f.readyStatus === '200, 401', 'numbers become their text')
check(f.arm64 && !f.amd64, 'arch ticks follow the draft')
check(M.fromDraft({ ...draft, arch: [] }).amd64, 'an unstated arch shows both ticked')

const typed = { ...blank, port: '80x', env: [{ name: 'A', kind: 'fixed', value: 'v' }, { name: '  ', kind: 'fixed', value: 'z' }] }
const d1 = M.toDraft(typed)
check(d1.ui_port === 0, 'a half-typed port is sent as 0 for the server to refuse, never guessed')
check(d1.env.length === 1, 'a row with no name is dropped')
check(M.toDraft({ ...blank, env: [{ name: 'K', kind: 'model', value: 'stale' }] }).env[0].value === '', 'a placeholder row drops its stale text')

check(M.slug('Open WebUI') === 'open-webui', 'slug')
check(M.slug('  2 Fast!! ') === 'fast', 'slug starts with a letter')
check(M.importUrlProblem('http://x/app.yaml') !== null, 'http import refused before sending')
check(M.importUrlProblem('https://github.com/o/r/blob/main/app.yaml') === null, 'https link accepted')
check(M.importUrlProblem('') !== null, 'empty link refused')
done()
