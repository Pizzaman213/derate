// The Functions section says what the engine's own list and the plan say.
//
//   node src/tabs/models/engineFunctions.check.mjs
//
// The page for ds4 showed vLLM's switches, which ds4 refuses, and none of
// ds4's own; and it never said that a schema was ignored.

import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './engineFunctions.ts')
const { check, done } = report()

const fn = (id, over = {}) => ({
  id, label: id, state: 'works', why: `why ${id}`, flags: [], needs: null, one_user: false, automatic: false,
  choices: [{ value: 'off', label: 'Off' }, { value: 'on', label: 'On' }], ...over,
})
const info = {
  name: 'ds4', engine_options: ['env', 'functions'], kv_dtypes: [],
  supports: { speculative: false, graph_capture: false, quantization: false, own_flags: false },
  functions: [
    fn('drafting', { one_user: true, automatic: true }),
    fn('exact', { needs: 'drafting' }),
    fn('images'),
    fn('cache', { choices: [{ value: '64', label: '64 GB' }, { value: '80', label: '80 GB' }] }),
    fn('chat', { choices: [] }),
    fn('json_schema', { state: 'refused', choices: [] }),
  ],
}
const plan = {
  chosen: { drafting: 'on' },
  model: {
    drafting: { extra_bytes: { on: 6 * 2 ** 30 }, file_bytes: 6 * 2 ** 30, file_repo: 'o/draft', speeds: [{ asked: 'prose', off: 21, on: 28 }], faster: true },
    exact: { extra_bytes: { on: 0 }, speeds: [{ asked: 'prose', off: 28, on: 27 }] },
    images: { why_not: 'ds4 reads pictures with another release of this model.' },
  },
}
const row = (id, chosen = {}, users = 1, p = plan) => M.functionRows(info, p, chosen, users).find((r) => r.id === id)

{
  check(M.functionRows(info, plan, {}, 1).length === 4, 'one row for each function there is something to pick')
  check(M.unavailable(info, 'refused').length === 1 && !M.unavailable(info, 'not_offered').length && M.builtIn(info).length === 1, 'the rest are listed, apart')
  check(row('drafting').value === '' && row('drafting').options[0].label === 'Auto (on)', 'Auto says what derate picked')
  check(row('drafting').facts[0] === 'Measured, off → on: prose 21 → 28 tok/s.', 'it says what was measured')
  const same = { ...plan, model: { drafting: { speeds: [{ asked: 'prose', off: 10, on: 10 }] }, cache: { speeds: [{ asked: 'prose', off: 10, on: 12 }] } } }
  check(row('drafting', {}, 1, same).facts[0] === 'Measured, off → on: prose 10 → 10 tok/s.', 'one there for speed says when it is no faster')
  check(row('cache', {}, 1, same).facts[0] === 'Measured, 64 GB → 80 GB: prose 10 → 12 tok/s.', 'a size keeps its spelling')
  const size = { chosen: {}, model: { cache: { extra_bytes: { 80: 16 * 2 ** 30 } } } }
  check(row('cache', {}, 1, size).facts[0] === '80 GB takes 16.0 GiB more memory.', 'at the default, a cost names the choice it is of')
  check(row('cache', { cache: '80' }, 1, size).facts[0] === 'Takes 16.0 GiB more memory.', 'and is its own once picked')
  check(row('drafting', { drafting: 'off' }).facts.at(-1) === 'On downloads 6.0 GiB from o/draft the first time.', 'so does a download, and whose it is')
  const reads = (off, on) => row('images', {}, 1, { chosen: {}, model: { images: { reads: { off, on } } } }).facts
  check(reads(751, 98)[0] === 'Reading a long prompt, off → on: 751 → 98 tok/s, so replies start later.', 'what slows the reading says so')
  check(!reads(751, 737).length && !reads(201, 223).length, 'and not for a tenth, or for two runs that differ the other way')
  check(!row('exact').facts.length, 'two runs of the same speed are not called a difference')
}
{
  check(row('images').blocked === plan.model.images.why_not, 'a file that cannot have it gives the server’s own reason')
  const none = { chosen: {}, model: { cache: { why_not: 'held in memory whole.' } } }
  check(row('cache', {}, 1, none).options[0].label === 'Not used', 'and does not show the engine’s default as its own')
  check(row('cache').blocked === 'Nobody has measured it with this file.', 'a function with no row cannot be picked')
  check(row('drafting', {}, 2).blocked?.includes('one user'), 'one user at a time is said when there are two')
  check(row('exact', {}, 1, { ...plan, chosen: {} }).blocked === null, 'picking it turns on what it needs')
  check(row('exact', {}, 2).blocked?.includes('one user'), 'and it is held back by what holds that back')
  check(row('exact', { drafting: 'off' }).blocked === 'Turn on drafting first.', 'and is named when it is off')
  check(M.planFor(info, { ...plan, engine: 'vllm' }) === null && M.planFor(info, { ...plan, engine: 'ds4' }) !== null,
    'another engine’s plan says nothing about this one')
  check(row('images', {}, 1, null).blocked === null, 'nothing is called unmeasured before a plan has answered')
  const p = { chosen: {}, model: { drafting: { not_with: { images: 'ds4 stops drafting then.' } }, images: {} } }
  const both = 'ds4 stops drafting then.'
  check(row('drafting', { images: 'on' }, 1, p).blocked === `images is on. ${both}`, 'two that cannot both be on say so')
  check(row('images', { drafting: 'on' }, 1, p).blocked === `drafting is on. ${both}`, 'from either side')
  check(row('images', {}, 1, { ...p, chosen: { drafting: 'on' } }).blocked === null, 'but derate’s own pick gives way')
}
{
  const [drafting, , images] = info.functions
  check(M.setFunction({}, drafting, 'off').functions.drafting === 'off', 'off is sent where unsent means derate picks')
  check(!M.setFunction({ functions: { drafting: 'off' } }, drafting, '').functions, 'Auto is sent as nothing')
  check(!M.setFunction({ functions: { images: 'on' } }, images, 'off').functions, 'a default is sent as nothing')
  check(M.setFunction({ functions: { images: 'on' } }, drafting, 'on').functions.images === 'on', 'the others stay')
}
{
  const said = (chosen, p = plan) => M.functionsSummary(M.functionRows(info, p, chosen, 1), p)
  check(said({}) === 'Functions — drafting', 'the heading names what is on, derate’s pick included')
  check(said({ drafting: 'off' }) === 'Functions — all at their defaults', 'and says so when nothing is')
  check(said({ drafting: 'off', cache: '80' }) === 'Functions — cache 80 GB', 'a size is named with its function')
}
{
  const can = M.takes(info)
  check(!Object.values(can).some(Boolean), 'none of vLLM’s controls are offered for an engine that refuses them')
  check(Object.entries(M.takes(null)).every(([k, v]) => v === (k !== 'offload')), 'all but offload are shown until the list has loaded')
}
done()
