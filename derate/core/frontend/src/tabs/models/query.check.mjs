import { load, report } from '../../check/harness.mjs'
const M = await load(import.meta.url, './query.ts')
const V = await load(import.meta.url, './views.ts')
const { check, done } = report()

const eq = (a, b) => JSON.stringify(a) === JSON.stringify(b)
check(eq(M.parseHfLink('https://huggingface.co/Qwen/Qwen3-8B'), { repo: 'Qwen/Qwen3-8B', quant: null }), 'a plain hub link')
check(M.parseHfLink('hf.co/unsloth/Qwen3-8B-GGUF:Q4_K_M')?.quant === 'Q4_K_M', 'hf.co with a quant')
check(M.parseHfLink('hf.co/unsloth/Qwen3-8B-GGUF:q4_k_m')?.quant === 'Q4_K_M', 'the quant is upper-cased')
check(M.parseHfLink('https://huggingface.co/Qwen/Qwen3-8B/tree/main')?.repo === 'Qwen/Qwen3-8B', 'a page inside the repo names the repo')
check(M.parseHfLink('huggingface.co/models/x') === null, '/models is not an owner')
check(M.parseHfLink('huggingface.co/datasets/a/b') === null, '/datasets is not an owner')
check(M.parseHfLink('Qwen/Qwen3-8B') === null, 'a bare id is not a link')
const gg = M.parseHfLink('https://huggingface.co/unsloth/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-UD-Q4_K_XL.gguf')
check(eq(gg, { repo: 'unsloth/Qwen3-8B-GGUF', quant: 'UD-Q4_K_XL' }), 'a resolve link names the repo and its UD quant')
check(M.parseHfLink('huggingface.co/unsloth/Qwen3-8B-GGUF/blob/main/Qwen3-8B-q8_0.gguf')?.quant === 'Q8_0', 'a blob link names its quant, upper-cased')
check(M.parseHfLink('hf.co/unsloth/Qwen3-8B-GGUF/resolve/main/BF16/Qwen3-8B-BF16.gguf')?.quant === 'BF16', 'a file in a folder still names its quant')
check(M.parseHfLink('hf.co/a/b/resolve/main/model.gguf')?.quant === null, 'a filename with no quant names none')

const q = M.parseQuery('fits on:spark-26af qwen quant:q4 engine:vllm color:x')
check(eq(q.filters, [{ key: 'fits' }, { key: 'on', value: 'spark-26af' }, { key: 'quant', value: 'q4' }, { key: 'engine', value: 'vllm' }]), 'four filters parsed')
check(q.words === 'qwen color:x', 'an unknown key stays a word')
check(eq(q.filterTokens, ['fits', 'on:spark-26af', 'quant:q4', 'engine:vllm']), 'filter tokens kept as typed')
const e = M.parseQuery('on: qwen')
check(e.filters.length === 0 && e.words === 'qwen', 'an empty on: is dropped')
check(M.parseQuery('https://huggingface.co/Qwen/Qwen3-8B').link?.repo === 'Qwen/Qwen3-8B', 'a link parses as a link')

const row = (o) => ({
  key: o.model_id, label: o.model_id, where: ['hub'], servedNames: [],
  verdict: null, reason: null, basis: null, predicted_decode_tps: null, headroom: null, total_params: null,
  dtype: null, nativeDtype: null, requantized: false, warnings: [], checking: false, cachedOn: [],
  bytesOnDisk: null, deployments: [], providers: [], offers: [], downloads: null, likes: null, gated: null,
  tags: [], pipelineTag: null, kind: null, quantHint: null, detail: '', remoteOnly: false, unservedOnly: false,
  staticVerdict: null, needBytes: null, fitContext: null, fitSeqs: null, ...o,
})
const hub = row({ model_id: 'Qwen/Qwen3-30B-A3B', dtype: 'bf16', verdict: 'wont_fit', pipelineTag: 'text-generation', kind: 'text' })
const disk = row({ model_id: 'Qwen/Qwen3-8B', where: ['ondisk'], cachedOn: ['spark-26af'], dtype: 'q4_k_m', verdict: 'fits' })
const live = row({
  model_id: 'meta/Llama-3', where: ['running'], quantHint: 'Q8_0',
  deployments: [{ state: 'ready', node_ids: ['spark-4d38'], runtime: 'vllm' }],
})
const rows = [hub, disk, live]

check(M.rowPasses(disk, { key: 'fits' }) && M.rowPasses(live, { key: 'fits' }) && !M.rowPasses(hub, { key: 'fits' }), 'fits: running and fitting rows only')
check(M.rowPasses(disk, { key: 'on', value: '26af' }) && M.rowPasses(live, { key: 'on', value: '4d38' }) && !M.rowPasses(hub, { key: 'on', value: 'spark' }), 'on: cached or deployed nodes')
check(M.rowPasses(disk, { key: 'quant', value: 'q4' }) && M.rowPasses(live, { key: 'quant', value: 'q8' }) && !M.rowPasses(hub, { key: 'quant', value: 'q4' }), 'quant: dtype or hint')
check(M.rowPasses(hub, { key: 'task', value: 'text' }) && !M.rowPasses(disk, { key: 'task', value: 'text' }), 'task: a kind, and a row of unknown kind is not one')
check(M.rowPasses(hub, { key: 'task', value: 'text-gen' }), 'task: a hub tag still works')
const tts = row({ model_id: 'a/tts', kind: 'speech', pipelineTag: 'text-to-speech' })
check(!M.rowPasses(tts, { key: 'task', value: 'text' }), 'task:text does not take in text-to-speech')
check(M.rowPasses(row({ model_id: 'a/e', kind: 'embedding' }), { key: 'task', value: 'embed' }), 'task: a half-typed kind already narrows')
check(M.rowPasses(live, { key: 'engine', value: 'vl' }) && !M.rowPasses(live, { key: 'engine', value: 'sglang' }) && !M.rowPasses(disk, { key: 'engine', value: 'vllm' }), 'engine: a live deployment runtime prefix')
check(!M.rowPasses({ ...live, deployments: [{ state: 'failed', node_ids: [], runtime: 'vllm' }] }, { key: 'engine', value: 'vllm' }), 'engine: a failed deployment is not running on it')
check(eq(M.parseQuery('qwen pinned').filters, [{ key: 'pinned' }]), 'pinned parses as a filter')
const pins = new Set([disk.model_id])
check(M.rowPasses(disk, { key: 'pinned' }, { pins }) && !M.rowPasses(hub, { key: 'pinned' }, { pins }) && !M.rowPasses(disk, { key: 'pinned' }), 'pinned: only rows in the pin set')
check(M.suggest('pin', { nodes: [], rows }).some((s) => s.title === 'Filters' && s.items.some((i) => i.text === 'pinned' && i.action.query === 'pinned ')), 'pin offers the pinned keyword')

const ctx = {
  nodes: [
    { id: 'spark-26af', freeBytes: 40 * 2 ** 30, running: 1 },
    { id: 'spark-4d38', freeBytes: null, running: 0 },
    { id: 'pi', freeBytes: 2 ** 30, running: 0 },
  ],
  rows,
}
const fin = M.suggest('quant:q', ctx).find((s) => s.title === 'Finish the filter')
check(fin != null && fin.items.length > 0 && fin.items.every((i) => i.text.startsWith('quant:q')), 'quant: completes from the rows')
check(fin?.items.every((i) => /^(1 model|\d+ models)$/.test(i.note)), 'quant: notes count models')
const on = M.suggest('fits on:sp', ctx).find((s) => s.title === 'Finish the filter')
check(eq(on?.items.map((i) => i.text), ['on:spark-26af', 'on:spark-4d38']), 'on: completes node ids by prefix')
check(on?.items[0].note === '40.0 GiB free · 1 running' && on?.items[1].note === '— free · 0 running', 'on: notes say free memory and running count')
check(on?.items[0].action.query === 'fits on:spark-26af ', 'completion replaces the last token')
const eng = M.suggest('engine:vl', ctx).find((s) => s.title === 'Finish the filter')
check(eq(eng?.items.map((i) => i.text), ['engine:vllm']), 'engine:vl completes to engine:vllm')
const models = M.suggest('qw', ctx).find((s) => s.title.startsWith('Models matching'))
check(eq(models?.items.map((i) => i.text), ['Qwen/Qwen3-8B', 'Qwen/Qwen3-30B-A3B']), 'local rows come before hub-only rows')
check(eq(models?.items[0].hits, [[0, 2]]), 'the hit range marks the words')
const R = await load(import.meta.url, './rows.ts')
check(R.matches(disk, 'qwen 8b') && R.matches(disk, '8B qwen'), 'every word, in any order')
check(!R.matches(disk, 'qwen llama'), 'and every one of them')
check(!R.matches({ ...disk, tags: ['ab'], detail: 'cd' }, 'bcd'), 'a word never matches across two fields')
check(eq(R.hitRanges('Qwen/Qwen3-8B', '8b qwen'), [[0, 4], [11, 13]]), 'each word is marked, in text order')
check(eq(R.hitRanges('abcd', 'abc bcd'), [[0, 4]]), 'overlapping words are one mark')
const tagged = row({ model_id: 'a/other', where: ['ondisk'], tags: ['qwen', '8b'], cachedOn: ['spark-26af'], verdict: 'fits' })
check(M.suggest('qwen 8b', { nodes: [], rows: [tagged, disk] }).at(-1).items[0].text === disk.model_id, 'a model called that comes before one tagged with it')
check(eq((await load(import.meta.url, './sorts.ts')).groupRows([tagged, disk], 'fits', 'qwen 8b')[0].rows.map((x) => x.model_id), [disk.model_id, 'a/other']), 'in the list too')
check(models?.items[0].band === 'fits' && models?.items[1].band === 'wont', 'model suggestions carry their band for the lamp')
check(M.suggest('fi', ctx).some((s) => s.title === 'Filters' && s.items.some((i) => i.text === 'fits')), 'fi offers the fits keyword')
const link = M.suggest('hf.co/Qwen/Qwen3-8B', ctx)
check(link.length === 1 && link[0].items[0].note === 'already known to this cluster', 'a link is the only section and knows the row')
const fresh = M.suggest('hf.co/org/New-Model', ctx)
check(fresh[0].items[0].note === 'Added org/New-Model from the link. derate reads its config next, then checks the fit.', 'an unknown repo says what happens next')

// A plain word offers the filter it could mean, and never applies it.
const offers = (text, extra = []) =>
  M.suggest(text, { ...ctx, rows: [...rows, ...extra] }).find((s) => s.title === 'Show only')?.items ?? []
const pic = row({ model_id: 'a/v', kind: 'vision' })
check(eq(offers('vision', [pic]).map((i) => [i.text, i.note, i.action.query]), [['Vision models', '1 model', 'task:vision ']]), 'vision offers the kind, with its count')
check(offers('qwen image', [pic])[0]?.action.query === 'qwen task:vision ', 'taking an offer swaps the word and keeps the rest')
check(offers('q4')[0]?.action.query === 'quant:q4_k_m ', 'a quant')
check(offers('4d38')[0]?.action.query === 'on:spark-4d38 ', 'a machine by part of its name')
check(offers('vision').length === 0, 'nothing is offered that would show nothing')
check(M.parseQuery('vision').filters.length === 0, 'the word alone is still a word')

// The bar: finished filters are chips, the rest is the box, and together they
// are the query again.
const bar = (q) => { const b = M.splitBar(q); return [b.chips.map((c) => c.label), b.text] }
check(eq(bar('task:text task:embedding qwen 8b'), [['Text or Embedding'], 'qwen 8b']), 'one chip per group, words stay in the box')
check(eq(bar('quant:q4'), [[], 'quant:q4']) && eq(bar('quant:q4 '), [['Q4'], '']), 'a space finishes a typed filter')
check(eq(bar('on: '), [[], 'on: ']), 'a key with no value is not a filter yet')
check(eq(bar('qwen  8b '), [[], 'qwen  8b ']), 'typing spaces in the words is left alone')
check(eq(bar('fits fits '), [['Fits'], '']), 'a filter typed twice is said once')
for (const q of ['task:text qwen 8b', 'fits on:a ', 'qwen', '', 'qwen fits 8b']) {
  const b = M.splitBar(q)
  check(eq(M.parseQuery(M.joinBar(b.tokens, b.text)), { ...M.parseQuery(q) }), `the bar loses nothing: ${JSON.stringify(q)}`)
}
check(eq(bar(M.toggleFilter('qwen', 'task:text')), [['Text'], 'qwen']), 'a tick adds its filter and keeps the words')
check(M.toggleFilter('TASK:text qwen', 'task:text').trim() === 'qwen', 'a second tick takes it out, however it was typed')
check(M.toggleFilter('quant:q4', 'quant:q4').trim() === '', 'also when it was typed and not yet finished')
check(eq(bar(M.withoutChip('task:text fits task:vision qwen', 'task')), [['Fits'], 'qwen']), 'removing a chip removes its whole group')
check(M.parseQuery('fits https://huggingface.co/Qwen/Qwen3-8B').link?.repo === 'Qwen/Qwen3-8B', 'a link pasted beside a filter is still a link')

// Two ticks in one column widen; ticks in two columns narrow.
const f = (text) => M.parseQuery(text).filters
const embed = row({ model_id: 'Qwen/Qwen3-Embedding-0.6B', where: ['ondisk'], cachedOn: ['spark-26af'], dtype: 'bf16', kind: 'embedding', verdict: 'fits' })
check(M.passes(hub, f('task:text task:embedding')) && M.passes(embed, f('task:text task:embedding')), 'two kinds: either one')
check(M.passes(disk, f('quant:q4 quant:q8')) && M.passes(live, f('quant:q4 quant:q8')), 'two quants: either one')
check(!M.passes(embed, f('task:embedding on:spark-4d38')) && M.passes(embed, f('task:embedding on:spark-26af')), 'a kind and a machine: both')
check(!M.passes(embed, f('fits pinned'), { pins: new Set() }), 'fits and pinned are two questions, so both')
check(M.passes(hub, []), 'no filters keep everything')

// The menu: every token parses back as itself, and every count is the number
// of rows the list then draws -- counted here by picking the choice for real.
const all = [...rows, embed, tts]
const scope = { view: 'cluster', words: '', showWont: false, pins: new Set([disk.model_id]), hub: { ids: new Set(), kind: 'all', onlyFits: false } }
const menuFor = (text, s = scope) =>
  M.filterMenu({ nodes: ctx.nodes, rows: all, filters: f(text) }, (fs) => V.countShown(all, fs, s))
const menu = menuFor('')
const tokens = menu.flatMap((s) => s.choices.map((c) => c.token))
check(tokens.every((t) => eq(M.parseQuery(t).filterTokens, [t])), 'every choice parses back as its own filter')
check(eq(menu.map((s) => s.title), ['Status', 'On a machine', 'Kind', 'Quant', 'Running on']), 'the five columns, in order')
check(menu.every((s) => s.note), 'every column says what it is about')
for (const [text, s] of [['', scope], ['task:embedding', scope], ['quant:q4', scope], ['fits on:spark-26af', scope], ['', { ...scope, view: 'fits' }], ['', { ...scope, words: 'qwen' }]]) {
  const bad = menuFor(text, s).flatMap((sec) => sec.choices).filter((c) => {
    const key = M.parseQuery(c.token).filters[0].key
    const others = f(text).filter((x) => x.key !== key)
    const { here, found } = V.visibleRows(all, [...others, ...f(c.token)], s)
    return here.length + found.length !== c.count
  })
  check(bad.length === 0, `every count is what the list draws (${s.view}${s.words ? `, ${s.words}` : ''}${text ? `, ${text}` : ''})`)
}
check(menu.every((s) => s.choices.every((c) => c.count > 0)), 'a choice that would show nothing is left out')
check(V.viewCount([embed, row({ model_id: 'a/unchecked', where: ['ondisk'] }), row({ model_id: 'h/hit', verdict: 'fits' })], 'fits', scope) === 1, '"Fits here" counts neither an unchecked model nor a search hit')
check(menuFor('task:vision').flatMap((s) => s.choices).some((c) => c.token === 'task:vision' && c.on && c.count === 0), 'unless it is ticked, so it can be unticked')
check(menuFor('TASK:Embedding').flatMap((s) => s.choices).find((c) => c.token === 'task:embedding').on, 'a tick ignores the case it was typed in')
// Kept, remembered and, when it finds nothing, led somewhere.
check(M.asBar('quant:q4') === 'quant:q4 ' && M.asBar('fits qwen') === 'fits qwen' && M.asBar(null) === '', 'a kept filter comes back as a chip')
check(eq(M.withRecent(['a', 'b'], ' B '), ['B', 'a']) && M.withRecent(['1', '2', '3', '4', '5'], '6').length === 5, 'recent searches: newest first, once each, five at most')
check(eq(M.withRecent(['a'], 'https://huggingface.co/Qwen/Qwen3-8B'), ['a']) && eq(M.withRecent(['a'], ' '), ['a']), 'a link or an empty bar is not a search')
check(M.describeQuery('quant:bf16 task:text task:vision qwen 8b') === 'BF16 and Text or Vision and “qwen 8b”', 'a query in words')
const recents = M.suggest(' ', { ...ctx, recent: ['quant:bf16'] })
check(recents[0].title === 'Recent searches' && recents[0].items[0].text === 'BF16' && recents[0].items[0].action.query === 'quant:bf16 ', 'an empty bar offers them')
check(M.suggest('', ctx).length === 0, 'and nothing when there are none')
const out = (q, s = scope) => V.waysOut(all, q, s)
check(eq(out('quant:q4 task:embedding').map((w) => w.label), ['Remove Q4 to see 1 model', 'Remove Embedding to see 1 model']), `each filter that could come off, with what it leaves: ${JSON.stringify(out('quant:q4 task:embedding'))}`)
check(out('task:vision nosuch').at(-1).label.startsWith('Clear everything to see'), 'when no single one helps, all of it')
const elsewhere = out('qwen', { ...scope, view: 'providers', words: 'qwen' })
check(eq(elsewhere.filter((w) => 'view' in w).map((w) => w.view), ['fits', 'cluster']), `other views that have it: ${JSON.stringify(elsewhere)}`)
for (const q of ['quant:q4 task:embedding', 'task:vision nosuch', 'qwen quant:nope'])
  check(out(q).every((w) => { const p = M.parseQuery(w.query ?? q); const v = w.view ?? scope.view; return V.countShown(all, p.filters, { ...scope, view: v, words: p.words }) === Number(w.label.match(/see ([\d,]+)/i)[1]) }), `no way out leads to another empty list: ${q}`)
check(!M.filterMenu({ nodes: [], rows: [], filters: [] }, () => 0).length, 'an empty column is left out')
done()
