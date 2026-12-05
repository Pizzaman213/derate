// "Chosen for you": what the Serve pane says derate decided, and that it
// stops saying so the moment the operator decides instead.
//
//   node src/tabs/models/autoChoice.check.mjs

import { load, report } from '../../check/harness.mjs'

const A = await load(import.meta.url, './autoChoice.ts')
const { check, done } = report()

const engine = { field: 'runtime', value: 'sglang', reason: 'sglang: benchmarked fastest', evidence: 'measured', passed_over: [] }
const rec = { repo_id: 'org/m-AWQ', label: 'awq', dtype: 'awq', reason: 'awq: best throughput', goal: 'throughput', evidence: 'rule' }
const base = { runtime: 'sglang', runtimeAuto: true, auto: [engine], variantAuto: true, variant: { repo_id: 'org/m-AWQ', label: 'awq' }, recommended: rec, goal: 'throughput' }

const both = A.autoNotes(base)
check(both.map((n) => n.label).join(',') === 'Engine,Weights', 'an auto engine and auto weights are two lines, engine first')
check(both[0].reason === engine.reason && both[0].measured === true && both[0].source === 'chosen', 'the engine line is the server sentence, marked measured')
check(both[1].reason === rec.reason && both[1].measured === false, 'the weights line is the ladder sentence, marked as a rule')

const mine = A.autoNotes({ ...base, runtimeAuto: false, runtime: 'vllm' })
check(mine[0].source === 'yours' && mine[0].value === 'vllm' && !/benchmark/.test(mine[0].reason),
  'once the operator picks an engine, the server reason is no longer shown as if it applied')

const opened = A.autoNotes({ ...base, variant: { repo_id: 'org/m-GPTQ', label: 'gptq' } })
check(opened[1].value === 'gptq' && /repository you opened/.test(opened[1].reason) && opened[1].reason.includes('awq'),
  'when the opened repository stood instead of the recommendation, both are named')

check(A.autoNotes({ ...base, variantAuto: false })[1].source === 'yours', 'a hand-picked row says so')
check(A.autoNotes({ ...base, auto: [], recommended: null, variant: null }).length === 0,
  'nothing chosen, nothing said')

done()
