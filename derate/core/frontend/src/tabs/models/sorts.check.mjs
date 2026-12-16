// The Models list's seven sorts (`sorts.ts`), with no coordinator.
//
//   cd derate/core/frontend && node src/tabs/models/sorts.check.mjs

import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { load, PY_ROOT, report } from '../../check/harness.mjs'

const S = await load(import.meta.url, './sorts.ts')
const R = await load(import.meta.url, './rows.ts')
const { check, done } = report()

const GIB = 2 ** 30
const base = R.registryRows({ models: [{ model_id: 'a/m', label: 'm', detail: '', where: ['ondisk'], served_names: [], deployments: [], providers: [], offers: [], cached_on: [], bytes_on_disk: null, default_context: null, default_concurrency: null }] })[0]
const row = (id, o = {}) => ({ ...base, key: id, model_id: id, label: id, weightsOn: o.cachedOn ?? [], ...o })
const dep = (state, ...node_ids) => ({ deployment_id: 'd', served_name: 'x', state, runtime: 'vllm', node_ids, last_error: null })
const fit = (need, spare, o = {}) => ({ verdict: spare < 0 ? 'wont_fit' : 'fits', basis: 'live', needBytes: need * GIB, headroom: spare * GIB, ...o })

// One row of every shape the list can hold.
const rows = [
  row('Qwen/live', { kind: 'text', deployments: [dep('ready', 'n1')], verdict: 'wont_fit', needBytes: 9 * GIB, headroom: -GIB, predicted_decode_tps: 30 }),
  row('Qwen/starting', { kind: 'text', deployments: [dep('launching', 'n1', 'n2')] }),
  row('Qwen/failed', { kind: 'text', deployments: [dep('failed', 'n2')], cachedOn: ['n1'], ...fit(4, 10), predicted_decode_tps: 50 }),
  row('qwen/disk', { kind: 'vision', cachedOn: ['n1', 'n2'], ...fit(20, 10), predicted_decode_tps: 10 }),
  row('google/pull', { kind: 'text', ...fit(40, 10), predicted_decode_tps: 22 }),
  row('google/slow', { kind: 'text', cachedOn: ['n2'], ...fit(8, 10), verdict: 'fits_degraded', predicted_decode_tps: 9.9 }),
  // Verdicts at a format nobody is known to have made.
  row('a/shrunk', { kind: 'text', cachedOn: ['n1'], ...fit(26, 1), nativeDtype: 'bf16', dtype: 'q6_k', requantized: true, predicted_decode_tps: 40 }),
  row('a/busy', { kind: 'text', cachedOn: ['n1'], ...fit(15, 1), nativeDtype: 'bf16', dtype: 'q8_0', requantized: true, staticVerdict: 'fits', predicted_decode_tps: 40 }),
  row('a/config', { kind: 'text', cachedOn: ['n1'], weightsOn: [], ...fit(3, 10), predicted_decode_tps: 40 }),
  row('google/later', { kind: null, cachedOn: ['n1'], ...fit(90, -50), staticVerdict: 'fits', predicted_decode_tps: 12 }),
  row('google/never', { kind: 'text', ...fit(700, -600), staticVerdict: 'wont_fit', predicted_decode_tps: 2 }),
  row('a/embed', { kind: 'embedding', cachedOn: ['n1'], ...fit(2, 10), predicted_decode_tps: 120 }),
  row('a/voice', { kind: 'speech', cachedOn: ['n1'], bytesOnDisk: GIB }),
  row('a/ears', { kind: 'transcription', cachedOn: ['n1'], bytesOnDisk: 2 * GIB }),
  row('nobody', { cachedOn: ['n1'] }),
  row('p/served', { where: ['provider'], remoteOnly: true }),
  row('p/offered', { where: ['offered'], unservedOnly: true, offers: [{ provider_id: 'o', display_name: 'OpenRouter', served_name: 'x' }] }),
]
const by = (sort, list = rows) => S.groupRows(list, sort)
const titles = (sort) => by(sort).map((g) => g.title).join(' | ')
const under = (sort, id) => by(sort).find((g) => g.rows.some((r) => r.model_id === id)).title

console.log('--- every sort ---')
check(S.SORTS.length === 7 && S.SORTS.every((s) => s.label.endsWith('?')), 'seven sorts, each a question')
check(S.SORTS[0].label === 'Does it fit?', 'opening on "Does it fit?"')
for (const { id, label } of S.SORTS) {
  const groups = by(id)
  const ids = groups.flatMap((g) => g.rows.map((r) => r.model_id))
  check(ids.length === rows.length && new Set(ids).size === rows.length, `${label} every model is under exactly one heading`)
  check(new Set(groups.map((g) => g.title)).size === groups.length && groups.every((g) => g.title && g.rows.length), `${label} no heading is empty or said twice`)
  check(groups.slice(-2).map((g) => g.title).join() === 'On a provider,Not served', `${label} what only a provider has comes last`)
  check(groups.slice(0, -2).every((g) => (g.band !== null) === (id === 'fits')), `${label} a row says its verdict unless the heading does`)
}
check(by('fits').at(-1).note === 'from OpenRouter', 'the price sheet says whose it is')

console.log('--- the answers ---')
check(titles('do') === 'Use now | Starting or stopping | Downloaded, and it fits | Download first | Find a smaller version | Free some memory first | Check first | Won’t run here | On a provider | Not served', 'What can I do with it?')
check(under('do', 'Qwen/failed') === 'Downloaded, and it fits', 'a failed launch does not make a model usable')
check(under('do', 'a/config') === 'Download first' && under('where', 'a/config') === 'Not downloaded', 'a folder with only a config in it is not a download')
check(['fits', 'do', 'size', 'speed'].every((s) => /smaller/.test(under(s, 'a/shrunk'))), 'a model that fits only in a smaller format never reads as fitting')
check(!R.fitsNow(rows.find((r) => r.model_id === 'a/shrunk')), 'nor counts as it')
check(under('do', 'a/busy') === 'Free some memory first' && under('size', 'a/busy') === 'Bigger than what’s free' && under('speed', 'a/busy') === 'Speed of a smaller format', 'one that fits as published on an idle machine is not told to shrink')
check(titles('kind') === 'Text | Vision | Text to speech | Speech to text | Embedding | Kind unknown | On a provider | Not served', 'What is it for?')
check(titles('where') === 'On several machines | Only on n1 | Only on n2 | Not downloaded | On a provider | Not served', 'Where is it?')
check(under('where', 'Qwen/live') === 'Only on n1' && under('where', 'Qwen/starting') === 'On several machines', 'a running model is where it runs')
check(under('where', 'Qwen/failed') === 'Only on n1', 'a failed launch holds no machine')
check(titles('size') === 'Running or starting | Up to 8 GiB | 8 to 32 GiB | 32 to 64 GiB | Only in a smaller format | Bigger than what’s free | Not worked out yet | On a provider | Not served', 'How big is it?')
check(under('size', 'google/slow') === 'Up to 8 GiB', 'a bound belongs to the smaller heading')
check(under('size', 'Qwen/live') === 'Running or starting', 'a running model is not called too big for what is free')
check(by('size', [row('x/y', { ...fit(630, -522), basis: 'static' })])[0].title === 'Bigger than an idle machine can hold', 'nothing is said about free memory nobody read')
check(titles('speed') === 'Running or starting | Fast | Slow | Speed of a smaller format | Doesn’t write text | No speed yet | On a provider | Not served', 'How fast is it?')
check(under('speed', 'qwen/disk') === 'Fast' && under('speed', 'google/slow') === 'Slow', 'the line is where the fit gate draws it')
check(under('speed', 'a/embed') === 'Doesn’t write text', 'an embedding model has no speed, whatever was predicted')
check(titles('maker') === 'a | google | Qwen | No publisher named | On a provider | Not served', 'Who made it? A to Z, whatever the case')
const gate = readFileSync(join(PY_ROOT, 'backend/contracts/constants.py'), 'utf8').match(/^DEGRADED_TPS_THRESHOLD = ([\d.]+)/m)
check(gate && Number(gate[1]) === S.SLOW_BELOW_TPS, 'the slow line is the fit gate’s own number')

console.log('--- folding and order ---')
const folded = Object.fromEntries(S.SORTS.map((s) => [s.id, by(s.id).filter((g) => g.folds).map((g) => g.title).join()]))
check(JSON.stringify(folded) === JSON.stringify({
  fits: 'On disk, not checked,Not served',
  do: 'Check first,Not served',
  kind: 'Not served',
  where: 'Not served',
  size: 'Not worked out yet,Not served',
  speed: 'No speed yet,Not served',
  maker: 'Not served',
}), 'what has no answer yet folds, and nothing else')
check(by('size').flatMap((g) => g.rows).map((r) => r.model_id).indexOf('a/embed') < by('size').flatMap((g) => g.rows).map((r) => r.model_id).indexOf('Qwen/failed'), 'smallest first')
check(by('speed')[0].rows.map((r) => r.model_id).join() === 'Qwen/live,Qwen/starting' && by('speed')[1].rows.map((r) => r.model_id).join() === 'Qwen/failed,a/config,google/pull,google/later,qwen/disk', 'fastest first')
const hub = [row('h/a', { downloads: 5, trendingScore: 9, lastModified: '2026-01-01T00:00:00Z' }), row('h/b', { downloads: 50, trendingScore: 1, lastModified: '2026-06-01T00:00:00Z' }), row('h/c')]
const order = (s) => S.groupRows(hub, s).flatMap((g) => g.rows).map((r) => r.model_id.slice(2)).join('')
check(order('trending') === 'abc' && order('downloads') === 'bac' && order('updated') === 'bac', 'the hub’s own orders, unknown last')
done()
