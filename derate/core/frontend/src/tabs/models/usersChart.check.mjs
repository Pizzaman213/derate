// The users chart's rows, wall markers and measured points.
//
//   node src/tabs/models/usersChart.check.mjs

import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './usersChart.ts')
const { check, done } = report()

const resp = {
  bandwidth_gbps: 273,
  basis: 'live',
  caveat: 'The low end of the estimate.',
  series: [
    { context: 8192, wall_users: 12, points: [
      { users: 1, ceiling_tps_each: 40, ceiling_tps_total: 40, queued: false },
      { users: 12, ceiling_tps_each: 30, ceiling_tps_total: 360, queued: false },
      { users: 16, ceiling_tps_each: 28, ceiling_tps_total: 336, queued: true },
    ] },
    { context: 32768, wall_users: 0, points: [{ users: 1, ceiling_tps_each: 35, ceiling_tps_total: 35, queued: true }] },
  ],
}
const bench = { points: [
  { users: 1, tps_each_mean: 38.5, ttft_ms_p50: 90, tps_total: 38.5, requests: 2, errors: 0 },
  { users: 4, tps_each_mean: null, ttft_ms_p50: null, tps_total: null, requests: 8, errors: 8 },
] }

const d = M.toChartRows(resp, ['BF16'], bench)
check(d.rows.filter((r) => r.series === 'BF16').map((r) => `${r.x}:${r.y}`).join(',') === '1:40,12:30,16:28', 'one row per point, y is tok/s each')
check(d.rows.some((r) => r.series === '32k'), 'an unnamed series falls back to its context')
check(d.verticalMarkers.length === 1 && d.verticalMarkers[0].x === 12 && d.verticalMarkers[0].series === 'BF16', 'a wall marker per series with a wall above 0')
const measured = d.rows.filter((r) => r.series === M.MEASURED_SERIES)
check(measured.length === 1 && measured[0].y === 38.5, 'measured points without a rate are dropped')
check(d.pointsOnly.join() === M.MEASURED_SERIES, 'the measured series is drawn as dots')
check(M.toChartRows(resp, ['a', 'b'], null).pointsOnly.length === 0, 'no benchmark, no dots series')

const marked = M.toChartRows(resp, ['BF16'], null, { x: 4, series: 'BF16' })
check(
  marked.verticalMarkers.some((m) => m.x === 4 && m.series === 'BF16' && m.label === M.settingLabel(4) && m.label === 'your setting: 4'),
  'the your-setting marker sits at seqs on the picked series',
)
check(M.toChartRows(resp, ['BF16'], null).verticalMarkers.every((m) => !m.label.startsWith('your setting')), 'no setting, no marker')
// The setting on the wall itself: drawn at one x, so one label, both facts --
// two labels there were drawn over each other into an unreadable smear.
const onWall = M.toChartRows(resp, ['BF16'], null, { x: 12, series: 'BF16' }).verticalMarkers.filter((m) => m.x === 12)
check(onWall.length === 1 && onWall[0].label === 'BF16: KV full at 12 · your setting: 12', 'a setting on the wall shares its label')
check(M.ctxLabel(8192) === '8k' && M.ctxLabel(6656) === '6.5k', 'a context that is not whole k keeps its half')

// The sentence under the chart. A node whose bandwidth the probe does not
// know (an RTX 5090 is not in its table) gets ceiling_tps_each: null from the
// server, and `.toFixed` on it was an uncaught TypeError that took the screen.
check(
  M.ceilingSentence(resp, 'BF16', 12) === 'At 8k, BF16 fits 12 users before the KV cache is full. About 30 tok/s each at your 12 requests at once and a full context, if memory is the limit.',
  'the sentence quotes the ceiling at the chosen requests at once',
)
const noBw = { ...resp, bandwidth_gbps: 0, series: [{ context: 8192, wall_users: 12, points: [
  { users: 1, ceiling_tps_each: null, ceiling_tps_total: null, queued: false },
] }] }
let unknownSaid = null
try { unknownSaid = M.ceilingSentence(noBw, 'BF16', 1) } catch (e) { unknownSaid = `threw ${e}` }
check(
  unknownSaid === "At 8k, BF16 fits 12 users before the KV cache is full. No tok/s estimate: this node's memory bandwidth is not known.",
  `an unknown bandwidth says so instead of throwing (got ${unknownSaid})`,
)
check(
  M.ceilingSentence({ ...noBw, bandwidth_gbps: 1008 }, 'BF16', 1) === 'At 8k, BF16 fits 12 users before the KV cache is full.',
  'offloaded weights have no rate, and the sentence does not blame the bandwidth',
)
check(M.sameOffload(undefined, {}) && M.sameOffload({ kv_offload_gb: 8 }, null), 'no offloaded weights on either side is the same launch')
check(!M.sameOffload(null, { cpu_offload_gb: 6 }) && !M.sameOffload({ cpu_offload_gb: 6 }, { cpu_offload_gb: 6, cpu_offload_experts: true }),
  'a benchmark with its weights elsewhere is not this launch measured')
check(M.toChartRows(noBw, ['BF16'], null).rows.every((r) => r.y === null), 'an unknown ceiling stays null in the rows, never 0')

const ttftResp = {
  ...resp,
  series: [
    { context: 8192, prompt_tokens: 8192, wall_users: 2, points: [
      { users: 1, ceiling_tps_each: 40, ceiling_tps_total: 40, queued: false, ttft_floor_s: 0.5 },
      { users: 2, ceiling_tps_each: 38, ceiling_tps_total: 76, queued: false, ttft_floor_s: 1.0 },
      { users: 4, ceiling_tps_each: 30, ceiling_tps_total: 120, queued: true, ttft_floor_s: null },
    ] },
  ],
}
const t = M.toTtftRows(ttftResp, ['8k'], bench)
check(t.rows.filter((r) => r.series === '8k').map((r) => `${r.x}:${r.y}`).join(',') === '1:0.5,2:1,4:null', 'ttft rows are the floor in seconds; a null floor stays a gap')
const tm = t.rows.filter((r) => r.series === M.MEASURED_SERIES)
check(tm.length === 1 && tm[0].x === 1 && tm[0].y === 0.09, 'measured first token is p50 ms / 1000, nulls dropped')
check(t.pointsOnly.join() === M.MEASURED_SERIES, 'measured first token is dots')
check(t.verticalMarkers.length === 1 && t.verticalMarkers[0].x === 2, 'ttft keeps the wall marker')

check(M.contextChips(131072).join() === '8192,32768,65536,131072', 'chips: every preset within the window')
check(M.contextChips(2097152).map(M.ctxLabel).join() === '8k,32k,64k,128k,256k,512k,1M,2M', 'chips: 8k, then 32k doubling, in k then M')
check(M.contextChips(40960).join() === '8192,32768', 'chips: presets only -- a window that is not one gets no chip')
check(M.comparedContexts(9728, M.contextChips(40960)).join() === '8192,9728,32768', 'compared: the one in use and its nearest neighbours in doublings')
check(M.comparedContexts(32768, M.contextChips(262144)).join() === '8192,32768,65536,131072', 'compared: at most four, the current one kept')

done()
