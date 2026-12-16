// What one row of the Models list says (`rowView.ts`), with no coordinator.
//
//   cd derate/core/frontend && node src/tabs/models/rowView.check.mjs

import { load, report } from '../../check/harness.mjs'

const V = await load(import.meta.url, './rowView.ts')
const R = await load(import.meta.url, './rows.ts')
const { check, done } = report()

const GIB = 2 ** 30
const row = (over) => ({
  ...R.registryRows({ models: [{ model_id: 'a/m', label: 'm', detail: '', where: ['ondisk'], served_names: [], deployments: [], providers: [], offers: [], cached_on: ['n1'], bytes_on_disk: null, default_context: null, default_concurrency: null }] })[0],
  ...over,
})
const dep = { deployment_id: 'd1', served_name: 'm', state: 'ready', runtime: 'vllm', node_ids: ['n1'], last_error: null }

console.log('--- speed ---')
check(V.speedText(row({ kind: 'text', predicted_decode_tps: 22.4 })) === '22 tok/s est.', 'a prediction says it is one')
check(V.speedText(row({ kind: 'text', predicted_decode_tps: 9.12 })) === '9.1 tok/s est.', 'one decimal under ten')
check(V.speedText(row({ kind: 'embedding', predicted_decode_tps: 120 })) === null, 'an embedding model writes no text, so no tok/s')
check(V.speedText(row({ kind: 'speech', predicted_decode_tps: 120 })) === null, 'nor does a speech model')
check(V.speedText(row({ kind: 'transcription', predicted_decode_tps: 50 })) === '50 tok/s est.', 'speech to text does write text')
check(V.speedText(row({ kind: null, predicted_decode_tps: null })) === null, 'no prediction is no number, not a zero')
check(V.speedText(row({ kind: 'text', predicted_decode_tps: 22 }), { load: { decode_tps: 31.6 } }) === '32 tok/s now', 'a measured rate replaces the estimate')
check(V.speedText(row({ kind: 'text', predicted_decode_tps: 22 }), { load: { decode_tps: 0 }, tokens_per_sec: 0 }) === '22 tok/s est.', 'an idle engine is not 0 tok/s')

console.log('--- memory ---')
const need = (h, basis = 'live', verdict = 'fits') => V.memoryUse(row({ verdict, basis, needBytes: 20 * GIB, headroom: h * GIB }))
check(need(60).text === '20.0 of 80.0 GiB' && need(60).share === 0.25 && !need(60).over, 'need against the budget the verdict used')
check(need(-15, 'live', 'wont_fit').text === '20.0 GiB, 5.0 free' && need(-15, 'live', 'wont_fit').share === 1, 'too big for what is free says so, with a full bar')
check(need(-15, 'static', 'wont_fit').text === '20.0 GiB, 5.0 at most', 'the idle ceiling is never called free')
check(need(-30, 'live', 'wont_fit').text === '20.0 GiB, 0.0 free', 'a budget below zero is zero')
const disk = V.memoryUse(row({ bytesOnDisk: 3 * GIB }))
check(disk.text === '3.0 GiB on disk' && disk.share === null, 'no verdict: what it takes on disk, and no bar')
check(V.memoryUse(row({ bytesOnDisk: 4000 })).text === '4 KiB on disk', 'a small file is not 0.0 GiB')
check(V.memoryUse(row({})) === null, 'nothing known is nothing said')
check(V.memoryUse(row({ deployments: [dep], verdict: 'wont_fit', needBytes: 5, headroom: -1 })) === null, 'a running model is not judged against memory it already holds')

const early = R.decorate([row({ bytesOnDisk: 7 })], R.capacityIndex(null), R.cacheIndex(null), new Set())[0]
check(early.weightsOn.join() === 'n1' && early.bytesOnDisk === 7, 'a disk report still on its way does not empty the list')

console.log('--- facts ---')
const facts = (o) => V.rowFacts(row(o)).join(' | ')
check(facts({ detail: 'dense · bf16 · 8.2B', nativeDtype: 'bf16', dtype: 'bf16', quantHint: 'bf16', pipelineTag: 'text-generation' }) === 'BF16', 'the quant once, and nothing a column already says')
check(facts({ nativeDtype: 'bf16', dtype: 'q4_k_m', requantized: true }) === 'BF16 | would fit at Q4_K_M', 'a smaller quant is offered as arithmetic, not as the file')
check(facts({ downloads: 1200, where: ['hub'], cachedOn: [], weightsOn: [] }) === '1,200 downloads', 'downloads on a model that is not here')
check(facts({ downloads: 1200 }) === '', 'and not on one that is')

console.log('--- the word ---')
const word = (...states) => V.rowWord(row({ deployments: states.map((state) => ({ ...dep, state })) })).label
check(word('ready') === 'Running' && word('launching') === 'Starting' && word('stopping') === 'Stopping', 'a model still loading is not running yet')
check(word('failed', 'launching') === 'Starting' && word('stopping', 'ready') === 'Running', 'its live deployments decide')
check(facts({ deployments: [dep] }) === 'vLLM', 'an engine goes by its own name')

console.log('--- folding ---')
const G = await load(import.meta.url, './sorts.ts')
const groups = G.groupRows([row({ key: 'a' }), row({ key: 'b', verdict: 'fits' })], 'fits')
check(groups.map((g) => g.title).join() === 'Fits here,On disk, not checked', 'unchecked models have their own heading')
check(G.groupRows([row({ weightsOn: [] })], 'fits')[0].title === 'Not checked', 'which says "on disk" only when every one has its weights there')
check(R.isCollapsibleBand('unchecked') && !R.isCollapsibleBand('fits'), 'and it folds')
done()
