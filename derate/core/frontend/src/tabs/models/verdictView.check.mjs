import { load, report } from '../../check/harness.mjs'
const M = await load(import.meta.url, './verdictView.ts')
const { check, done } = report()

const is = (w, label, signal) => w.label === label && w.signal === signal
const base = { running: false, routing: false, providerRuntime: false, variant: null, result: null, checking: false }
const plan = (fit, fit_live = null) => ({ fit, fit_live })
const variant = { verdict: 'fits', static_fits: true, launchable: true, file_bytes: 1, context: 1 }

check(is(M.planWord({ ...base, running: true, routing: true }), 'Running', 'live'), 'running wins over everything')
check(is(M.planWord({ ...base, routing: true }), 'Provider', 'idle'), 'routing reads Provider')
check(is(M.planWord({ ...base, providerRuntime: true, variant }), 'not judged here', 'idle'), 'a provider runtime reads the lamp off the variant')
check(is(M.planWord({ ...base, providerRuntime: true }), 'Not checked', 'idle'), 'a provider runtime with no variant is not checked')
check(is(M.planWord({ ...base, checking: true }), 'Checking…', 'idle'), 'no result while checking')
check(is(M.planWord(base), 'Not checked', 'idle'), 'no result, not checking')
check(is(M.planWord({ ...base, result: plan(null) }), 'Not checked', 'idle'), 'a result with no fit')
check(is(M.planWord({ ...base, result: plan({ verdict: 'wont_fit' }, { verdict: 'fits' }) }), 'Won’t fit', 'fault'), 'static refusal is a fault')
check(is(M.planWord({ ...base, result: plan({ verdict: 'fits' }, { verdict: 'wont_fit' }) }), 'Not now', 'warn'), 'live-only refusal is Not now')
check(is(M.planWord({ ...base, result: plan({ verdict: 'fits' }, { verdict: 'fits_degraded' }) }), 'Slow', 'warn'), 'degraded live is Slow')
check(is(M.planWord({ ...base, result: plan({ verdict: 'fits_degraded' }) }), 'Slow', 'warn'), 'degraded static with no live is Slow')
check(is(M.planWord({ ...base, result: plan({ verdict: 'fits' }, { verdict: 'fits' }) }), 'Fits', 'live'), 'otherwise Fits')

// Refused by something that is not memory: LFM3 read a green "Fits" over "not
// in the model registry", with no Serve button and no word on why.
const refused = { allowed: false, reason: 'Lfm3ForCausalLM is not in the model registry', override_required: false, override_param: null, overrides: [] }
const tickable = { ...refused, override_required: true, override_param: 'allow_over_live_memory', overrides: [{ param: 'allow_over_live_memory', reason: 'x' }] }
const withServe = (serve, fit, live = null) => ({ ...plan({ verdict: fit }, live && { verdict: live }), serve })
check(is(M.planWord({ ...base, result: withServe(refused, 'fits', 'fits') }), 'Can’t run', 'fault'), 'an engine refusal is Can’t run, not Fits')
check(is(M.planWord({ ...base, result: withServe(refused, 'fits_degraded', 'fits_degraded') }), 'Can’t run', 'fault'), 'nor Slow')
check(is(M.planWord({ ...base, result: withServe(refused, 'fits', 'wont_fit') }), 'Can’t run', 'fault'), 'nor Not now: freeing memory would not help')
check(is(M.planWord({ ...base, result: withServe(refused, 'wont_fit') }), 'Won’t fit', 'fault'), 'a memory refusal stays Won’t fit')
check(is(M.planWord({ ...base, result: withServe(tickable, 'fits', 'wont_fit') }), 'Not now', 'warn'), 'a refusal with a box to tick stays Not now')
check(is(M.planWord({ ...base, running: true, result: withServe(refused, 'fits') }), 'Running', 'live'), 'and a running model is running')
check(is(M.planLamp(withServe(refused, 'fits', 'fits')), 'can’t run', 'fault'), 'the selected row says what the heading says')
check(M.diskWord(false, false, false) === null, 'nothing is said about the disk before it is read')
check(M.diskWord(true, true, true) === 'on disk' && M.diskWord(true, false, true) === 'not downloaded', 'a partial download is not on disk')
check(M.diskWord(true, null, true) === 'on disk' && M.diskWord(true, null, false) === 'not downloaded', 'with no size to check, whether any of it is there')

const BANDS = [
  ['running', false, 'Running', 'live'], ['fits', false, 'Fits', 'live'], ['degraded', false, 'Slow', 'warn'],
  ['notnow', false, 'Not now', 'warn'], ['wont', false, 'Won’t fit', 'fault'], ['unchecked', true, 'Checking…', 'idle'],
  ['unchecked', false, 'Not checked', 'idle'], ['elsewhere', false, 'Provider', 'idle'], ['unserved', false, 'Not served', 'idle'],
]
for (const [b, c, l, s] of BANDS) check(is(M.bandWord(b, c), l, s), `band ${b}${c ? ' (checking)' : ''} reads ${l}`)

const P = [[74e6, '74M'], [0.49e9, '0.5B'], [30.5e9, '30.5B'], [671e9, '671B'], [1.026e12, '1.0T'], [null, '']]
for (const [n, s] of P) check(M.formatParams(n) === s, `formatParams(${n}) is '${s}'`)
check(M.gib(null) === '—', 'gib(null) is a dash')
check(M.gib(2 ** 30 * 5) === '5.0 GiB', 'gib keeps one decimal under 100')
check(M.gib(2 ** 30 * 150) === '150 GiB', 'gib drops decimals at 100 and over')
done()
