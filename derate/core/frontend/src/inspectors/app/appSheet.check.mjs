// The app sheet (`?open=app:<id>`): which entry, what stands in for usage,
// when the logs open on their own, and the two columns.
import { load, report } from '../../check/harness.mjs'

const A = await load(import.meta.url, './appSheet.ts')
const { check, done } = report()

const installed = { model: 'qwen', key_id: 'k1', key_name: 'app: Hermes', key_expires_at: null, key_status: 'active', key_rotates_at: null, installed_at: 1, installed_by: 'a', login_user: null }
const entry = (over = {}) => ({ id: 'hermes', title: 'Hermes Agent', installed, state: 'running', job: null, orphan: false, has_readme: true, has_changelog: false, ...over })
const usage = { window_s: 86400, requests: 0, tokens_in: 0, tokens_out: 0 }

// Entry pick and gone
check(A.pickEntry({ apps: [entry(), entry({ id: 'webui' })] }, 'webui').id === 'webui', 'the entry is picked by id')
check(A.pickEntry({ apps: [entry()] }, 'nope') === null && A.pickEntry(null, 'hermes') === null, 'an unknown id, or no report yet, is null')
check(A.goneText('nope') === 'nope is no longer installed.', 'gone, by id')
check(A.goneText('hermes', 'Hermes Agent') === 'Hermes Agent is no longer installed.', 'gone, by title when known')
check(A.topologyApp([{ apps: [] }, { apps: [{ id: 'hermes', usage }] }], 'hermes').usage === usage && A.topologyApp([], 'x') === null, 'the topology entry is found on any node')

// Usage column
check(JSON.stringify(A.usageView(entry(), { usage })) === '{"kind":"stats","keyId":"k1"}', 'a key and recorded usage: the key\'s own stats (zeros included)')
check(JSON.stringify(A.usageView(entry(), null)) === '{"kind":"stats","keyId":"k1"}', 'no topology entry yet: still the stats')
const notRec = A.usageView(entry(), { usage: null })
check(notRec.kind === 'not-recorded' && notRec.text === 'usage not recorded (telemetry off)', 'usage null: not recorded, never empty charts')
const noKey = A.usageView(entry({ installed: null }), null)
check(noKey.kind === 'no-key' && noKey.text === 'Usage appears once Hermes Agent has its key.', 'installing, no key yet: says when')

const foreign = entry({ installed: null, foreign: true })
check(!A.sections(foreign).includes('logs'), "another derate's app: no logs, which the server refuses")
check(A.usageView(foreign, null).text === 'Its usage is counted by the derate that installed it.', 'and its usage is not promised here')

// Logs open on their own when something is wrong
check(!A.logsOpen(entry()), 'running: logs closed')
check(A.logsOpen(entry({ state: 'dead' })) && A.logsOpen(entry({ state: 'absent' })), 'dead or missing container: logs open')
check(A.logsOpen(entry({ installed: null, state: 'absent', job: { error: 'pull failed' } })), 'a failed install: logs open')
check(A.logsOpen(entry({ orphan: true })), 'a definition that no longer loads: logs open')
check(!A.logsOpen(entry({ state: 'exited' })), 'stopped is not a failure: logs closed')

// Section order
check(JSON.stringify(A.sections(entry())) === '["controls","logs","about"]', 'the left column: controls, logs, about')
check(JSON.stringify(A.sections(entry({ installed: null, state: 'absent', has_readme: false }))) === '["controls"]', 'nothing installed, no README: controls only')
check(JSON.stringify(A.sections(entry({ has_readme: false, has_changelog: true }))) === '["controls","logs","about"]', 'a changelog alone still earns About')
done()
