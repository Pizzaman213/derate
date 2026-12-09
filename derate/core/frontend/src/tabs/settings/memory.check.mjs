// Hermetic: pure decisions, no coordinator and no browser.
//
// The Memory safeguards card's two rules that a type cannot see: a blank
// field means different things for the two numbers (the headroom has a null,
// the fraction does not), and Reset is offered only where there is a value in
// the settings file to take out. Bounds are NOT checked here because the
// client holds none -- the server refuses and its sentence is shown.
//
//   cd derate/core/frontend && node src/tabs/settings/memory.check.mjs

import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './memory.ts')

let failures = 0
const check = (ok, what) => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${what}`)
  if (!ok) failures++
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)

console.log('--- what a number field sends ---')

check(same(M.numberPatch('kv_measured_headroom', '1.5'), { kv_measured_headroom: 1.5 }), 'a headroom is sent as a number')
check(
  same(M.numberPatch('kv_measured_headroom', '  '), { kv_measured_headroom: null }),
  'a blank headroom asks for the built-in one (null), a real instruction',
)
check(M.numberPatch('kv_budget_fraction', '') === null, 'a blank fraction sends nothing: the fraction has no null')
check(same(M.numberPatch('kv_budget_fraction', '0.8'), { kv_budget_fraction: 0.8 }), 'a fraction is sent as a number')
check(M.numberPatch('kv_budget_fraction', 'abc') === null, 'text that is not a number is never sent')
check(M.numberPatch('kv_measured_headroom', 'Infinity') === null, 'Infinity is never sent')
// Out of range IS sent: the server owns the bounds and answers with a sentence.
check(same(M.numberPatch('kv_budget_fraction', '7'), { kv_budget_fraction: 7 }), 'an out-of-range number reaches the server to be refused there')

console.log('--- reset ---')

const data = (sources) => ({
  sources: {
    kv_auto_fp8: 'default', kv_reserve_default: 'default',
    kv_measured_headroom: 'default', kv_budget_fraction: 'default', ...sources,
  },
})
check(M.canReset(data({ kv_auto_fp8: 'file' }), 'kv_auto_fp8'), 'a value in the file can be reset')
check(!M.canReset(data({}), 'kv_auto_fp8'), 'a default has nothing to reset')
check(!M.canReset(data({ kv_budget_fraction: 'env' }), 'kv_budget_fraction'), "an env value is the deployment's, not the screen's")

console.log('--- the card covers every memory setting ---')

check(
  same([...M.MEMORY_KEYS].sort(), ['kv_auto_fp8', 'kv_budget_fraction', 'kv_measured_headroom', 'kv_reserve_default']),
  'the four memory safeguards, and only those',
)
check(same(Object.keys(M.RESERVE_LABEL).sort(), ['measured', 'worst_case']), 'both reservation policies are labelled')

report('memory safeguards', failures)
