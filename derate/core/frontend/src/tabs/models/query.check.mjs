import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { load, PY_ROOT, report } from '../../check/harness.mjs'
const M = await load(import.meta.url, './query.ts')
const U = await load(import.meta.url, './suggest.ts')
const V = await load(import.meta.url, './views.ts')
const K = await load(import.meta.url, './kinds.ts')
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
  staticVerdict: null, needBytes: null, fitContext: null, fitSeqs: null, weightsOn: o.cachedOn ?? [], ...o,
})
// What the page hands over besides the words: the list's own scope and counts.
const scopeOf = (list, o = {}) => ({
  view: 'cluster', words: '', showWont: false, pins: new Set(), whole: M.wholeNames(list, ['spark-26af', 'spark-4d38', 'pi']),
  hub: { ids: new Set(), kind: 'all', onlyFits: false }, profiles: [], ...o,
})
const given = (list, o = {}, s = scopeOf(list, o.scope)) => ({ nodes: [], rows: list, count: (q) => V.countQuery(list, q, s), ...o })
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
check(U.suggest('pin', given(rows)).some((s) => s.title === 'Filters' && s.items.some((i) => i.text === 'pinned' && i.action.query === 'pinned ')), 'pin offers the pinned keyword')

const ctx = given(rows, {
  nodes: [
    { id: 'spark-26af', freeBytes: 40 * 2 ** 30, running: 1 },
    { id: 'spark-4d38', freeBytes: null, running: 0 },
    { id: 'pi', freeBytes: 2 ** 30, running: 0 },
  ],
})
const fin = U.suggest('quant:q', ctx).find((s) => s.title === 'Finish the filter')
check(fin != null && fin.items.length > 0 && fin.items.every((i) => i.text.startsWith('quant:q')), 'quant: completes from the rows')
check(fin?.items.every((i) => /^(1 model|\d+ models)$/.test(i.note)), 'quant: notes count models')
const on = U.suggest('fits on:sp', ctx).find((s) => s.title === 'Finish the filter')
check(eq(on?.items.map((i) => i.text), ['on:spark-26af', 'on:spark-4d38']), 'on: completes node ids by prefix')
check(on?.items[0].note === '40.0 GiB free · 1 running' && on?.items[1].note === '— free · 0 running', 'on: notes say free memory and running count')
check(on?.items[0].action.query === 'fits on:spark-26af ', 'completion replaces the last token')
const eng = U.suggest('engine:vl', ctx).find((s) => s.title === 'Finish the filter')
check(eq(eng?.items.map((i) => i.text), ['engine:vllm']), 'engine:vl completes to engine:vllm')
const models = U.suggest('qw', ctx).find((s) => s.title.startsWith('Models matching'))
check(eq(models?.items.map((i) => i.text), ['Qwen/Qwen3-8B', 'Qwen/Qwen3-30B-A3B']), 'local rows come before hub-only rows')
check(eq(models?.items[0].hits, [[0, 2]]), 'the hit range marks the words')
const R = await load(import.meta.url, './rows.ts')
check(R.matches(disk, 'qwen 8b') && R.matches(disk, '8B qwen'), 'every word, in any order')
check(!R.matches(disk, 'qwen llama'), 'and every one of them')
check(!R.matches({ ...disk, tags: ['ab'], detail: 'cd' }, 'bcd'), 'a word never matches across two fields')
check(eq(R.hitRanges('Qwen/Qwen3-8B', '8b qwen'), [[0, 4], [11, 13]]), 'each word is marked, in text order')
check(eq(R.hitRanges('abcd', 'abc bcd'), [[0, 4]]), 'overlapping words are one mark')
const tagged = row({ model_id: 'a/other', where: ['ondisk'], tags: ['qwen', '8b'], cachedOn: ['spark-26af'], verdict: 'fits' })
check(U.suggest('qwen 8b', given([tagged, disk])).at(-1).items[0].text === disk.model_id, 'a model called that comes before one tagged with it')
check(eq((await load(import.meta.url, './sorts.ts')).groupRows([tagged, disk], 'fits', 'qwen 8b')[0].rows.map((x) => x.model_id), [disk.model_id, 'a/other']), 'in the list too')
check(models?.items[0].word.label === 'Fits' && models?.items[1].word.signal === 'fault', 'model suggestions carry their band for the lamp')
check(U.suggest('fi', ctx).some((s) => s.title === 'Filters' && s.items.some((i) => i.text === 'fits')), 'fi offers the fits keyword')
const link = U.suggest('hf.co/Qwen/Qwen3-8B', ctx)
check(link.length === 1 && link[0].items[0].note === 'already known to this cluster', 'a link is the only section and knows the row')
const fresh = U.suggest('hf.co/org/New-Model', ctx)
check(fresh[0].items[0].note === 'Added org/New-Model from the link. derate reads its config next, then checks the fit.', 'an unknown repo says what happens next')

// A plain word offers the filter it could mean, and never applies it.
const offers = (text, extra = []) =>
  U.suggest(text, { ...given([...rows, ...extra]), nodes: ctx.nodes }).find((s) => s.title === 'Show only')?.items ?? []
const pic = row({ model_id: 'a/v', kind: 'vision', where: ['ondisk'], cachedOn: ['spark-26af'] })
check(eq(offers('vision', [pic]).map((i) => [i.text, i.note, i.action.query]), [['Vision models', '1 model', 'task:vision ']]), 'vision offers the kind, with its count')
check(offers('qwen image', [pic])[0]?.action.query === 'qwen task:vision ', 'taking an offer swaps the word and keeps the rest')
check(offers('q4')[0]?.action.query === 'quant:q4_k_m ', 'a quant')
check(offers('4d38')[0]?.action.query === 'on:spark-4d38 ', 'a machine by part of its name')
check(offers('vision').length === 0, 'nothing is offered that would show nothing')
const offered = (text, o) => U.suggest(text, { ...given([...rows, pic], o), nodes: ctx.nodes }).find((s) => s.title === 'Show only')?.items ?? []
check(offered('vision', { scope: { view: 'providers' } }).length === 0, 'in the view that is open, not somewhere else')
check(offered('qwen image')[0].note === '', 'no number when the words that are left have not been searched')
check(offered('task:vision vision').length === 0, 'a filter already on is not offered')
check(eq(offers('chat llm', [row({ model_id: 'a/t', kind: 'text', where: ['ondisk'] })]).map((i) => i.text), ['Text models']), 'two words for one filter offer it once')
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
const scope = scopeOf(all, { pins: new Set([disk.model_id]) })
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
check(eq(U.withRecent(['a', 'b'], ' B '), ['B', 'a']) && U.withRecent(['1', '2', '3', '4', '5'], '6').length === 5, 'recent searches: newest first, once each, five at most')
check(eq(U.withRecent(['a'], 'https://huggingface.co/Qwen/Qwen3-8B'), ['a']) && eq(U.withRecent(['a'], ' '), ['a']), 'a link or an empty bar is not a search')
check(M.describeQuery('quant:bf16 task:text task:vision qwen 8b') === 'BF16 and Text or Vision and “qwen 8b”', 'a query in words')
const recents = U.suggest(' ', { ...ctx, recent: ['quant:bf16'] })
check(recents[0].title === 'Recent searches' && recents[0].items[0].text === 'BF16' && recents[0].items[0].action.query === 'quant:bf16 ', 'an empty bar offers them')
check(U.suggest('', ctx).length === 0, 'and nothing when there are none')
const out = (q, s = scope) => V.waysOut(all, q, s)
check(eq(out('quant:q4 task:embedding').map((w) => w.label), ['Remove Q4 to see 1 model', 'Remove Embedding to see 1 model']), `each filter that could come off, with what it leaves: ${JSON.stringify(out('quant:q4 task:embedding'))}`)
check(out('task:vision nosuch').at(-1).label.startsWith('Clear everything to see'), 'when no single one helps, all of it')
// The rows this rule is for: a config with no weights, a launch that failed, a
// format nobody made, and one machine's name inside another's.
const shell = row({ model_id: 'a/config-only', where: ['ondisk'], cachedOn: ['spark-1'], weightsOn: [] })
const crashed = row({ model_id: 'a/crashed', where: ['catalog'], deployments: [{ state: 'failed', node_ids: ['spark-1'], runtime: 'vllm' }] })
const ten = row({ model_id: 'a/ten', where: ['ondisk'], cachedOn: ['spark-10'], nativeDtype: 'nvfp4', dtype: 'nvfp4' })
const shrunk = row({ model_id: 'a/shrunk', where: ['ondisk'], cachedOn: ['spark-1'], nativeDtype: 'bf16', dtype: 'q6_k', requantized: true, verdict: 'fits' })
const odd = [shell, crashed, ten, shrunk]
const whole = M.wholeNames(odd, ['spark-1', 'spark-10'])
const kept = (text) => odd.filter((r) => M.passes(r, f(text), { whole })).map((r) => r.model_id.slice(2)).join()
check(kept('on:spark-1') === 'shrunk', 'on a machine is running or downloaded there, and spark-1 is not spark-10')
check(V.countShown(odd, [], { ...scopeOf(odd), whole }) === 2, 'nor is a folder holding only a config a model on this cluster')
check(kept('on:spark') === 'ten,shrunk' && kept('on:park-1') === 'ten,shrunk', 'part of a name still matches')
check(kept('quant:fp4') === 'ten' && M.passes(ten, f('quant:nvfp4'), { whole }), 'and so does part of a format')
check(kept('quant:q6_k') === '' && kept('quant:bf16') === 'shrunk', 'a format the gate worked out is not one the model is in')
check(kept('fits') === '', 'and fitting in it is not fitting')
check(M.toggleFilter('fits: qwen', 'fits').trim() === 'qwen', 'a filter spelled another way unticks')
check(eq(M.splitBar('engine:constructor ').chips.map((c) => c.label), ['constructor']), 'a value that means nothing is only a word')

const tags = readFileSync(join(PY_ROOT, 'backend/models/resolver/kind.py'), 'utf8')
check(K.KINDS.every((k) => tags.includes(`"${k.task}": "${k.id}"`)), 'the tag each kind is searched by is one the server calls that kind')

// Hugging Face's own view: only the hub can say what other words would find.
const found = [row({ model_id: 'h/a', kind: 'text', dtype: 'bf16', verdict: 'fits' }), row({ model_id: 'h/b', kind: 'text', dtype: 'q8_0', verdict: 'wont_fit' })]
const hubbed = [...all, ...found]
const hubScope = (o = {}, s = {}) => scopeOf(hubbed, { view: 'hub', ...s, hub: { ids: new Set(found.map((r) => r.model_id)), kind: 'all', onlyFits: false, ...o } })
const ways = (q, s) => V.waysOut(hubbed, q, s)
check(ways('task:text quant:nope', hubScope())[0].label === 'Remove NOPE to see 2 models', 'a filter comes off the page the hub sent')
check(eq(ways('quant:q8', hubScope({ onlyFits: true, kind: 'text' })).slice(0, 2).map((w) => w.label), ['Remove Q8 to see 1 model', 'Include what doesn’t fit to see 1 model']), 'what only fits comes off too')
// "Only what fits" hides a model with no verdict, so it must not decide what is checked.
const unseen = [row({ model_id: 'h/a', kind: 'text' }), row({ model_id: 'h/b', kind: 'speech' }), row({ model_id: 'h/p', kind: 'text', remoteOnly: true })]
const unseenScope = scopeOf(unseen, { view: 'hub', hub: { ids: new Set(unseen.map((r) => r.model_id)), kind: 'text', onlyFits: true } })
check(V.visibleRows(unseen, [], unseenScope).here.length === 0 && eq(V.unjudged(unseen, [{ key: 'fits' }], unseenScope).map((r) => r.model_id), ['h/a']), 'a model hidden for want of a verdict is still checked, of the kind asked for')
check(ways('', hubScope({ ids: new Set(), kind: 'speech' }))[0].label === 'Look at every kind of model', 'and the kind does, when nothing surer is left to try')
check(ways('qwen quant:nope', hubScope({}, { words: 'qwen' })).every((w) => !('view' in w)), 'a view that would show nothing is not a way out')
check(ways('qwen', hubScope({ kind: 'speech' }, { words: 'qwen' })).some((w) => w.label === 'Look in On this cluster'), 'a view the hub answers again has no number on it')
check(V.countQuery(hubbed, 'other words', scope) === null && V.countQuery(hubbed, 'fits', scope) > 0, 'nor does a search not made yet')
check(eq(ways('zzz', hubScope({}, { words: 'zzz' })), [{ label: 'Clear the search', query: '' }]), 'there is always one way out')

// Saved setups are all here, so that view has numbers, offers and ways out too.
const saved = [{ name: 'fast', model_id: embed.model_id }, { name: 'fast', model_id: disk.model_id }]
const inProfiles = { ...scope, view: 'profiles', profiles: saved }
check(V.countQuery(all, 'task:embedding', inProfiles) === 1 && V.countQuery(all, 'fast 8b', inProfiles) === 1, 'profiles are counted by what they are for and by name')
check(eq(V.waysOut(all, 'task:vision', inProfiles).map((w) => w.label)[0], 'Remove Vision to see 2 saved profiles'), 'and their empty list says what to take off')
const offeredThere = U.suggest('vision', given(all, {}, inProfiles)).find((s) => s.title === 'Show only')
check(!offeredThere, 'nothing is offered that would show no profile')
check(V.waysOut(all, 'quant:nope', inProfiles).every((w) => !w.label.includes('undefined')) && V.waysOut(all, 'fast', { ...inProfiles, view: 'cluster', words: 'fast' }).some((w) => w.label === 'See 2 saved profiles in Profiles'), 'and the other views point at it')

const elsewhere = out('qwen', { ...scope, view: 'providers', words: 'qwen' })
check(eq(elsewhere.filter((w) => 'view' in w).map((w) => w.view), ['fits', 'cluster']), `other views that have it: ${JSON.stringify(elsewhere)}`)
for (const q of ['quant:q4 task:embedding', 'task:vision nosuch', 'qwen quant:nope']) {
  const s = { ...scope, words: M.parseQuery(q).words }
  check(V.waysOut(all, q, s).every((w) => {
    const n = w.label.match(/see ([\d,]+)/i)
    const p = M.parseQuery(w.query ?? q)
    return !n || V.countShown(all, p.filters, { ...s, view: w.view ?? s.view, words: p.words }) === Number(n[1])
  }), `every number on a way out is what it shows: ${q}`)
}
check(!M.filterMenu({ nodes: [], rows: [], filters: [] }, () => 0).length, 'an empty column is left out')
// A key pasted into the search box by mistake stays in the box.
for (const key of ['sk-or-v1-0123456789abcdef0123', 'hf_abcdefghijklmnopqrstuv', 'hf_abcdefg', `ej_0a1b2c3d_${'aB-3'.repeat(8)}`, `AIza${'aB-3'.repeat(9)}`, `aiza${'ab-3'.repeat(9)}`, `fw_${'a1B2'.repeat(6)}`, `derate-abcde12345_${'aB3'.repeat(12)}`, `qwen ${'a1b2'.repeat(8)}`])
  check(!U.mayKeep(key), `not kept: ${key.slice(0, 8)}…`)
for (const q of ['qwen fits quant:q4', 'Qwen/Qwen3-Next-80B-A3B-Instruct-GPTQ-Int4-128g', 'RedHatAI/DeepSeek-R1-Distill-Llama-70B-quantized.w4a16', ''])
  check(U.mayKeep(q), `kept: ${q || 'nothing'}`)
// The view picker: no figure before the hub has answered, and the unjudged apart.
const held = { fits: 4, unchecked: 396, cluster: 1234, hub: null, providers: 0, profiles: 0 }
const said = (id) => V.viewLabel(V.LIST_VIEWS.find((v) => v.id === id), held)
check(said('fits') === 'Fits here · 4 (396 not judged)' && said('hub') === 'Hugging Face' && said('providers') === 'Providers · 0', 'what the picker says each view holds')

done()
