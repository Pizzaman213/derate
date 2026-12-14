// clients.ts: what an app block and its client wire say on the Cluster tab.
// Null usage ("not recorded") and zero usage ("nothing sent") are two answers
// and must read as two. The wire shows only a live rate, and only while the
// app's key is drawing tokens.
import { load, report } from '../../check/harness.mjs'

const C = await load(import.meta.url, './clients.ts')
const { check, done } = report()

const u = (over) => ({ window_s: 86400, requests: 1204, tokens_in: 3100220, tokens_out: 412009, ...over })

check(C.usageLine(u({})) === '24h: 1,204 req · 3,100,220 in / 412,009 out', 'the day, in the usage screens\' own count format')
check(C.usageLine(null) === 'usage not recorded (telemetry off)', 'no rollups: says so, never zeros')
check(C.usageLine(u({ requests: 0, tokens_in: 0, tokens_out: 0 })) === '24h: 0 req · 0 in / 0 out', 'zero is a real zero')

const keys = [{ key_id: 'k-hermes', tokens_per_sec: 42 }, { key_id: 'k-idle', tokens_per_sec: 0 }, { key_id: 'k-null', tokens_per_sec: null }]
check(C.clientTokensPerSec(keys, 'k-hermes') === 42, 'the wire runs at its own key\'s live rate')
check(C.clientTokensPerSec(keys, 'k-idle') === 0 && C.clientTokensPerSec(keys, 'k-null') === 0, 'idle or unmeasured is still')
check(C.clientTokensPerSec(keys, 'k-gone') === 0 && C.clientTokensPerSec(keys, null) === 0, 'a key with no row (idle), or an app with no key, is still')
check(C.clientTokensPerSec(undefined, 'k-hermes') === 0, 'an older coordinator with no `keys` is still')
check(C.clientWireLabel(42) === '42.0 tok/s', 'the label is the live rate')
check(C.clientWireLabel(0) === null, 'an idle app\'s wire says nothing')
check(C.lastCallText(null, 1000) === 'never called', 'never called')
check(C.lastCallText(1000 - 240, 1000) === 'last call 4m ago', 'last call is relative')
done()
