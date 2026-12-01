// Hermetic: the rail's pure decisions -- headroom, cost, routing shares,
// scrub and the derived alert rows. No coordinator, no browser.
//
//   cd derate/core/frontend && node src/sidebar/panel.check.mjs
import { load, report } from '../check/harness.mjs'

const H = await load(import.meta.url, './headroom.ts')
const C = await load(import.meta.url, './cost.ts')
const R = await load(import.meta.url, './routingview.ts')
const S = await load(import.meta.url, './scrub.ts')
const A = await load(import.meta.url, './alerts.ts')

let failures = 0
const check = (ok, what) => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${what}`)
  if (!ok) failures++
}
const GiB = 1024 ** 3

// headroom
const h = H.headroom(68, 100 * GiB)
check(Math.round(h.freeBytes / GiB) === 32, '68% of 100 GiB leaves 32 GiB free')
check(H.headroom(null, 100 * GiB) === null, 'no reading is not zero used')
check(H.headroom(50, 0) === null, 'no addressable memory is not a division')
check(H.headroom(140, GiB).freeBytes === 0, 'over 100% clamps to nothing free')
const rows = [
  { model_id: 'a', label: '8B', total_params: 8, dtype: 'bf16', total: 20 * GiB, fits: true },
  { model_id: 'b', label: '70B', total_params: 70, dtype: 'fp8', total: 50 * GiB, fits: true },
  { model_id: 'c', label: '405B', total_params: 405, dtype: 'fp4', total: null, fits: true },
]
check(H.largestThatFits(rows, 60 * GiB).label === '70B', 'the largest model that fits in what is free')
check(H.largestThatFits(rows, 30 * GiB).label === '8B', 'less free, smaller model')
check(H.largestThatFits(rows, 1 * GiB) === null, 'nothing fits in 1 GiB')
check(H.fitChip(rows[1], 60 * GiB) === 'launch-ready', 'selected model fits -> launch-ready')
check(H.fitChip(rows[1], 40 * GiB) === 'wont-fit', 'selected model too big -> wont-fit')
check(H.fitChip(rows[2], 60 * GiB) === null, 'an unknown total gives no chip, never a guess')
check(H.fitChip(null, 60 * GiB) === null, 'no row, no chip')
check(H.headroomLine(h, rows[1]).includes('fits 70B at fp8'), 'the line names what fits')
check(H.headroomLine(null, null) === 'no memory reading', 'no reading says so')

// cost
const usd = C.usdPerMtok(300, 100, 0.12)
check(Math.abs(usd - ((0.3 * 0.12) / (100 * 3600)) * 1e6) < 1e-9, '$/Mtok = kW x $/kWh / (tok/s x 3600) x 1e6')
check(C.usdPerMtok(0, 100, 0.12) === null && C.usdPerMtok(300, 0, 0.12) === null && C.usdPerMtok(300, 100, 0) === null, 'any missing input is null, not 0')
check(C.tokensPerJoule(200, 100) === 0.5, 'tokens per joule is tok/s over watts')
check(C.tokensPerJoule(0, 100) === null, 'no watts, no efficiency')
const cmp = C.compareToRemote(1.0, [{ label: 'x', usd: 3 }, { label: 'y', usd: 1.4 }, { label: 'z', usd: null }])
check(cmp.label === 'y' && Math.abs(cmp.deltaUsd - 0.4) < 1e-9, 'compares to the nearest priced remote')
check(C.compareToRemote(1.0, [{ label: 'z', usd: null }]) === null, 'no priced remote, no comparison')
check(C.compareToRemote(null, [{ label: 'x', usd: 2 }]) === null, 'no local cost, no comparison')

// routing
const t = (id, completed) => ({ target_id: id, counters: completed == null ? null : { completed } })
const sh = R.observedShares([t('a', 90), t('b', 10)])
check(sh.get('a') === 0.9 && sh.get('b') === 0.1, 'actual share is completed over total')
check(R.observedShares([t('a', 0), t('b', 0)]).get('a') === null, 'no traffic is null, not 0%')
check(R.isSingleTarget([t('a', 1)]) && !R.isSingleTarget([t('a', 1), t('b', 1)]), 'one target is not routing')
check(R.meanLabel({ counters: { mean_duration_s: 0.25 } }) === '250 ms mean', 'sub-second mean in ms, and called a mean')
check(R.meanLabel({ counters: { mean_duration_s: null } }) === null, 'no observation, no label')

// scrub
const pts = [{ t: 0, v: 1 }, { t: 10, v: null }, { t: 100, v: 5 }]
check(S.pointAt(pts, 0).v === 1 && S.pointAt(pts, 1).v === 5, 'ends of the span read the ends')
check(S.pointAt(pts, 0.5).v !== null, 'a gap is skipped, never read as a value')
check(S.latest(pts).v === 5 && S.latest([{ t: 0, v: null }]) === null, 'latest is the last real value')

// derived alerts
const input = {
  nodes: [{ id: 'n1', label: 'n1', memoryUsedPct: 93 }, { id: 'n2', label: 'n2', memoryUsedPct: 90 }, { id: 'n3', label: 'n3', memoryUsedPct: null }],
  links: [
    { a: 'n1', b: 'n2', tuning: { calibrated: true, env: {}, rows: [{ error: 'x' }] } },
    { a: 'n1', b: 'n3', tuning: undefined },
  ],
  deployments: [{ served_name: 'm', state: 'failed', last_error: 'boom' }, { served_name: 'k', state: 'ready', last_error: null }],
  routing: [{ served_name: 'm', targets: [{ target_id: 't', circuit: 'open' }, { target_id: 'u', circuit: 'closed' }] }],
}
const keys = A.derivedAlertRows(input).map((r) => r.key).sort()
check(keys.join() === ['cooldown:m:t', 'crash:m', 'memory:n1', 'tuning:n1~n2'].join(), 'exactly the four conditions fire (90% is not over 90%, unknown is silent)')
check(A.derivedAlertRows({ nodes: [], links: [], deployments: [], routing: [] }).length === 0, 'nothing wrong, no rows')
check(A.derivedAlertRows(input).find((r) => r.key === 'crash:m').detail === 'boom', "a failed deployment's own error is the sentence")

report('sidebar panel', failures)
