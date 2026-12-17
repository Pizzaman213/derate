// clusterList.ts: what the Cluster list says. A lamp is a claim: green only
// when every target the router holds is admitting, and none at all before the
// router holds one.
import { load, report } from '../../check/harness.mjs'

const C = await load(import.meta.url, './clusterList.ts')
const { check, done } = report()

const up = { target_id: 'a', healthy: true, admitting: true }
const full = { target_id: 'b', healthy: true, admitting: false, admission_blocks: ['queue full'] }
const down = { target_id: 'c', healthy: false, admitting: false }
const value = (ts) => C.targetsSignal('m', ts).value

check(value([up, { ...up }]) === 'live', 'every target admitting is green')
check(value([up, full]) === 'warn' && C.targetsSignal('m', [up, full]).label === 'm: 1 of 2 targets admitting', 'some admitting is amber, and says how many')
check(value([full, down]) === 'fault', 'none admitting is red')
check(value([]) === 'idle' && value([null]) === 'idle', 'nothing routed yet claims nothing')
check(value([up, null]) === 'live', 'a target only in the draft does not turn a serving name amber')

const t = (kind, live, pending = null) => ({ id: 'x', label: 'x', kind, live, pending })
check(C.targetCount([t('local')]) === '1 local target', 'one local')
check(C.targetCount([t('local'), t('remote'), t('remote')]) === '1 local · 2 cloud targets', 'both kinds')
check(C.targetCount([]) === 'no targets', 'none')

check(C.targetLine(t('local', up), 70) === '70% share · admitting', 'share, then state')
check(C.targetLine(t('local', full), 30) === '30% share · not admitting: queue full', "the router's own reason, word for word")
check(C.targetLine(t('local', down), 0) === '0% share · unhealthy', 'a zero share is said')
check(C.targetLine(t('remote', null, 'add'), undefined) === 'not routed yet', 'a draft target')
check(C.targetLine(t('remote', up, 'remove'), undefined) === 'admitting · removed on Save', 'a cut target')

const row = (o) => ({ title: 'Qwen3-4B', served: 'qwen', rank: null, span: null, mtp: null, pending: null, ...o })
check(C.modelLine(row({})) === 'qwen', 'the served name')
check(C.modelLine(row({ served: 'Qwen3-4B' })) === '', 'not the same name twice')
check(C.modelLine(row({ span: 'TP 2', rank: { k: 2, n: 2 }, pending: 'stop' })) === 'qwen · TP 2 · rank 2 of 2 · stops on Save', 'split, rank and what Save will do')

const got = C.providerTargets([{ target_id: 'a' }, { target_id: 'z' }], [{ targets: [up] }, { targets: [down] }])
check(got[0] === up && got[1] === null, "a provider's rows find their router targets by id")
done()
