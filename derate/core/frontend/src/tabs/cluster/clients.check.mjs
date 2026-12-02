// clients.ts: what an app block and its client wire say on the Cluster tab.
// Null usage ("not recorded") and zero usage ("nothing sent") are two answers
// and must read as two.
import { load, report } from '../../check/harness.mjs'

const C = await load(import.meta.url, './clients.ts')
const { check, done } = report()

const u = (over) => ({ window_s: 86400, requests: 1204, tokens_in: 3100220, tokens_out: 412009, recent_s: 7200, recent_tokens: 12400, recent_requests: 30, ...over })

check(C.usageLine(u({})) === '24h: 1,204 req · 3,100,220 in / 412,009 out', 'the day, in the usage screens\' own count format')
check(C.usageLine(null) === 'usage not recorded (telemetry off)', 'no rollups: says so, never zeros')
check(C.usageLine(u({ requests: 0, tokens_in: 0, tokens_out: 0 })) === '24h: 0 req · 0 in / 0 out', 'zero is a real zero')
check(C.clientWireLabel(u({})) === '12,400 tok · 2h', 'the wire label is the recent window')
check(C.clientWireLabel(u({ recent_tokens: 0 })) === '0 tok · 2h', 'a quiet app labels its zero')
check(C.clientWireLabel(null) === null, 'not recorded: no label rather than a made-up zero')
check(C.clientTokensPerSec(u({ recent_tokens: 7200, recent_s: 7200 })) === 1 && C.clientTokensPerSec(u({ recent_tokens: 0 })) === 0 && C.clientTokensPerSec(null) === 0, 'particles run at the measured recent rate; unknown is still, never invented')
check(C.lastCallText(null, 1000) === 'never called', 'never called')
check(C.lastCallText(1000 - 240, 1000) === 'last call 4m ago', 'last call is relative')
done()
