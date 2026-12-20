import { load, report } from '../../check/harness.mjs'
const S = { ...(await load(import.meta.url, './sizes.ts')), ...(await load(import.meta.url, './memoryDrift.ts')) }
const R = await load(import.meta.url, './profiles.ts')
const { check, done } = report()

const GIB = 2 ** 30

// ── Words ───────────────────────────────────────────────────────────────────
check(S.inWords(65536) === '65,536 tokens is roughly 49,000 English words, prompt and answer together.', '64k tokens in words')
check(S.inWords(4096).includes('3,100 English words'), 'a short context is rounded to hundreds')
check(S.inWords(19).includes('roughly 14 English') && S.inWords(195).includes('roughly 150 English'), 'a very short one is not rounded up to 100 words')
check(!S.inWords(1).includes('roughly 0 '), 'never "0 English words"')
check(S.requestsAtOnce(1) === '1 request at once' && S.requestsAtOnce(16) === '16 requests at once', 'one request is singular')

// ── The boxes ───────────────────────────────────────────────────────────────
const box = (names, context, concurrency) => ({ names, context, concurrency, total_bytes: 1, usable_bytes: 2 })
const named = (...sizes) => sizes.map((c) => S.boxOf(c, sizes)).map((b) => `${b.title}: ${b.about}`)
check(
  named(box(['more'], 8192, 16), box(['balanced'], 65536, 4), box(['longest'], 262144, 1)).join(' ') ===
    'More requests: More at a time, each one shorter. Balanced: What derate picks by itself. Longest: One at a time, as long as it can be.',
  'the three boxes',
)
check(named(box(['more', 'balanced'], 65536, 1))[0] === 'Balanced: What derate picks by itself.', 'one request is never called many')
check(named(box(['more'], 65536, 16), box(['balanced'], 65536, 8))[0] === 'More requests: More at a time, in more memory.', 'nor the same length shorter')
check(named(box(['balanced'], 32768, 5), box(['longest'], 32768, 1))[1] === 'Smallest: One at a time, in less memory.', 'nor longest')
check(named(box(['newer'], 1, 1))[0] === 'newer: ', 'a name this build does not know is shown, not dropped')

// ── Which choice, and whose ─────────────────────────────────────────────────
const sizes = [{ names: ['more'], context: 4096, concurrency: 8, total_bytes: 1 }, { names: ['balanced'], context: 76800, concurrency: 3, total_bytes: 1 }]
check(S.choiceOf(sizes, 76800, 3) === sizes[1], 'the numbers of a choice are that choice')
check(S.choiceOf(sizes, 76800, 2) === null, 'half a choice is nobody\'s')
const none = { context: null, concurrency: null }
const run = { context: 4096, concurrency: 8 }
check(S.sizeOwnerOf(none, run, 'last-run') === 'planner', 'nothing named: the planner chose')
check(S.sizeOwnerOf(run, run, 'last-run') === 'last-run', 'last run\'s numbers are not "you picked"')
check(S.sizeOwnerOf(run, run, 'loaded') === 'saved' && S.sizeOwnerOf(run, run, 'default') === 'saved', 'nor are a saved setup\'s')
check(S.sizeOwnerOf({ context: 8192, concurrency: 8 }, run, 'last-run') === 'you', 'one changed number makes it yours')
check(S.sizeOwnerOf(run, null, null) === 'you', 'and so does a link that names them')

check(S.machinesOwner(null, ['a'], 'last-run') === 'planner', 'no machines named: the planner picks them')
check(S.machinesOwner(['a'], ['a'], 'last-run') === 'last-run' && S.machinesOwner(['b'], ['a'], 'last-run') === 'you', "last run's machines are last run's until one is changed")
check(S.machinesOwner(['a'], ['a'], 'default') === 'saved', "and a saved setup's are the saved setup's")
check(
  [{ started_at: 1 }, { started_at: null }, { started_at: 3 }].sort(R.newestFirst).map((d) => d.started_at).join() === ',3,1',
  'newest first, one not started yet on top',
)

// ── The bar ─────────────────────────────────────────────────────────────────
const fit = { breakdown: { total: 54 * GIB, kv_cache: 27 * GIB }, usable_per_node: 60 * GIB }
const cut = S.slices(fit, 3)
check(cut.model + cut.each * cut.count === 54 * GIB, 'the slices add up to what the gate charged')
check(cut.drawn && !S.slices({ breakdown: { total: 10 * GIB, kv_cache: 1.7 * GIB }, usable_per_node: 60 * GIB }, 40).drawn, 'slices thinner than their dividers are one block')
check(S.slices({ breakdown: { total: 0, kv_cache: 0 } }, 3) === null && S.slices(null, 3) === null, 'no charge, no bar')

// ── When to ask again ───────────────────────────────────────────────────────
const judged = (gib) => ({ fit_live: { usable_per_node: gib * GIB } })
const ask = (j, f, at = null, now = 0) => S.askIn(j, f, at, now)
check(ask(judged(53.2), 53.0 * GIB) === null, 'ordinary churn does not re-plan')
check(ask(judged(53.2), 52.6 * GIB) === 0, '0.6 GiB gone does, at once: that launch is refused')
check(ask(judged(53.2), 60 * GIB) === 0, 'and so does memory coming back')
check(ask(judged(53.2), 20 * GIB, 1000, 4000) === 12_000, 'an answer that did not settle it is asked for again, later, and not on every reading')
check(ask(judged(53.2), 20 * GIB, 1000, 60_000) === 0, 'and never left standing')
check(S.settled(judged(53.2), 53 * GIB) && !S.settled(judged(53.2), 40 * GIB) && !S.settled(judged(53.2), null), 'the two agree within the churn')
check(ask(judged(53.2), null) === null && ask(null, 1) === null && ask({ fit_live: null }, 1) === null, 'no reading is not a change')
const row = (allocatable, gpus = []) => ({ allocatable, gpus })
check(S.freeNow([row(50), row(40)]) === 40, 'the least of the planned machines governs')
check(S.freeNow([row(50), row(null)]) === null, 'an unread machine is unread, not zero')
check(S.freeNow([row(60, [{ ticked: true, allocatable: 30 }, { ticked: true, allocatable: 28 }, { ticked: false, allocatable: 2 }])]) === 28, 'a rank is budgeted per card, among the chosen ones')
check(S.freeNow([]) === null, 'no machines, no reading')

// ── What is left ────────────────────────────────────────────────────────────
const gate = { headroom: 0.1 * GIB, usable_per_node: 53.2 * GIB }
check(S.leftOn(gate, 53.2 * GIB) === 0.1 * GIB, 'the binding machine has the headroom the verdict says')
check(S.leftOn(gate, null) === 0.1 * GIB, 'and so does one with no figure of its own')
check(Math.abs(S.leftOn(gate, 63.2 * GIB) - 10.1 * GIB) < 1024, 'a roomier machine has that much more')
check(S.leftOn({ headroom: -0.5 * GIB, usable_per_node: 53.2 * GIB }, 53.2 * GIB) < 0, 'short only where the gate refused')
done()
