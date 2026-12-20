// The machine board's GPU tiles and the VRAM line, checked against `board.ts`
// and `routes.ts` themselves.
//
//   node src/tabs/models/gpuTiles.check.mjs
//
// A node with several cards used to be one number: GPU 0 times the count, with
// its rank budgeted against the sum. The board now draws each card, lets the
// operator choose which ones a launch uses, and always says what memory the
// machine has. What can go wrong here is invisible to types: a tile that
// claims a card is in force when its machine is not ticked, a choice that
// empties a machine, a "VRAM" figure nobody read, and a URL that drops or
// renumbers a card on the way back in.

import { load, report } from '../../check/harness.mjs'

const B = await load(import.meta.url, './board.ts')
const R = await load(import.meta.url, '../../state/routes.ts')
const { check, done } = report()

const GIB = 2 ** 30
const card = (index, name = 'NVIDIA GeForce RTX 5090', gib = 31.8) => ({
  index,
  name,
  total_memory: gib * GIB,
  addressable_memory: (gib - 1) * GIB,
  memory_bandwidth_gbps: 1792.1,
})
const node = (id, over = {}) => ({
  profile: {
    node_id: id,
    hostname: id,
    address: '10.0.0.1',
    device_class: 'discrete',
    gpu_name: 'NVIDIA GeForce RTX 5090',
    gpu_count: 2,
    total_memory: 2 * 31.8 * GIB,
    addressable_memory: 2 * 30.8 * GIB,
    memory_bandwidth_gbps: 1792.1,
    compute_capability: '12.0',
    driver_version: '580',
    gpus: [card(0), card(1)],
    ...over,
  },
  healthy: true,
})
const spark = node('spark', {
  device_class: 'gb10',
  gpu_name: 'NVIDIA GB10',
  gpu_count: 1,
  total_memory: 119.7 * GIB,
  addressable_memory: 107.7 * GIB,
  gpus: [card(0, 'NVIDIA GB10', 119.7)],
})
const mem = (id, gpus, over = {}) => ({ node_id: id, allocatable: 20 * GIB, static_ceiling: 50 * GIB, gpus, ...over })
const noCache = { nodes: () => [], whole: () => [], bytes: () => null }

function board(over = {}) {
  return B.buildBoard({
    nodes: [node('rtx'), spark],
    memory: [
      mem('rtx', [
        { index: 0, name: 'RTX 5090', total: 31.8 * GIB, addressable: 30.8 * GIB, memory_bandwidth_gbps: 1792.1, used: 20 * GIB, allocatable: 7 * GIB },
        { index: 1, name: 'RTX 5090', total: 31.8 * GIB, addressable: 30.8 * GIB, memory_bandwidth_gbps: 1792.1, used: 1 * GIB, allocatable: 26 * GIB },
      ]),
      mem('spark', [{ index: 0, name: 'NVIDIA GB10', total: 119.7 * GIB, addressable: 107.7 * GIB, memory_bandwidth_gbps: 273, used: null, allocatable: null }], { allocatable: 90 * GIB, pool_used: 12 * GIB }),
    ],
    edges: [],
    deployments: [],
    cache: noCache,
    repoId: 'Qwen/Qwen3-4B',
    plannerChose: ['rtx'],
    placement: null,
    chosen: null,
    runtime: 'vllm',
    ...over,
  })
}
const row = (b, id) => b.rows.find((r) => r.nodeId === id)

// ── the VRAM line is always there, and always read off the probe ───────────
{
  const b = board()
  check(row(b, 'rtx').vram === '2 × RTX 5090 · 63.6 GiB VRAM', `two cards grouped by name: ${row(b, 'rtx').vram}`)
  check(row(b, 'spark').vram === 'GB10 · 120 GiB unified', `GB10 is one pool: ${row(b, 'spark').vram}`)
  const mixed = B.vramLabel(node('m', { gpus: [card(0), card(1, 'NVIDIA GeForce RTX 3090', 24)] }).profile)
  check(mixed === 'RTX 5090 + RTX 3090 · 55.8 GiB VRAM', `mixed cards are both named: ${mixed}`)
  const old = B.vramLabel(node('o', { gpus: undefined }).profile)
  check(old === '2 × RTX 5090 · 63.6 GiB VRAM', `an older agent still states count and total: ${old}`)
  const blank = B.vramLabel(node('b', { gpus: [], gpu_count: 0, total_memory: 0, gpu_name: '' }).profile)
  check(blank === 'GPU memory not reported', `nothing reported is said, never a number: ${blank}`)
  const cpu = B.vramLabel(node('pi', { device_class: 'cpu', gpus: [], gpu_count: 0, total_memory: 0 }).profile)
  check(cpu === 'no GPU · serves from host memory', `a CPU node says it has no GPU: ${cpu}`)
}

// ── a tile per card, each with its own figures ─────────────────────────────
{
  const b = board()
  const [g0, g1] = row(b, 'rtx').gpus
  check(row(b, 'rtx').gpus.length === 2, 'one tile per card')
  check(g0.label === 'GPU 0 · RTX 5090 · 31.8 GiB', `the card's own name and memory: ${g0.label}`)
  check(g0.allocatable === 7 * GIB && g1.allocatable === 26 * GIB, 'each card its own headroom, never a share of the sum')
  check(g0.ticked && g1.ticked, 'an untouched board uses every card of a machine in the plan')
  check(!g0.disabled && !g1.disabled, 'with two cards in force, either can be unticked')
  const one = row(b, 'spark').gpus[0]
  check(one.allocatable === 90 * GIB, "a one-card machine's tile is the machine's own figure")
  check(!one.ticked && one.disabled, 'a card on an unticked machine is not in force and cannot be chosen')
  check(/Tick the machine first/.test(one.disabledReason ?? ''), 'and says why')
  const old = B.buildBoard({ ...board(), nodes: [node('rtx', { gpus: undefined })], memory: [], edges: [], deployments: [], cache: noCache, repoId: 'x', plannerChose: ['rtx'], placement: null, chosen: null, runtime: 'vllm' })
  check(row(old, 'rtx').gpus.length === 0, 'an older agent gets no tiles, never invented ones')
}

// ── choosing cards ─────────────────────────────────────────────────────────
{
  const b = board()
  const only1 = B.toggleGpu(b, 'rtx', 0, false)
  check(JSON.stringify(only1) === '{"rtx":[1]}', `unticking card 0 leaves card 1: ${JSON.stringify(only1)}`)
  const b2 = board({ gpuChosen: only1 })
  const [g0, g1] = row(b2, 'rtx').gpus
  check(!g0.ticked && g1.ticked, 'the choice is what the tiles show')
  check(g1.disabled && /last GPU/.test(g1.disabledReason ?? ''), 'the last card of a ticked machine is locked')
  check(B.toggleGpu(b2, 'rtx', 1, false) === b2.gpuChosen, 'unticking the last card changes nothing')
  check(B.toggleGpu(b2, 'rtx', 0, true) === null, 'every card ticked again is spelled as no choice at all')
  check(B.requestGpuIds(b2)?.rtx?.[0] === 1, 'the request carries the choice for a machine in force')
  const elsewhere = board({ gpuChosen: only1, plannerChose: ['spark'] })
  check(B.requestGpuIds(elsewhere) === undefined, 'a choice on a machine not in force is not sent')
  check(row(elsewhere, 'rtx').gpus.every((g) => !g.ticked), 'and its cards are not drawn as in force')
  // one gpu_ids set applies to every rank of a plan: a second machine in force is
  // named with its own cards, never left out to be narrowed unseen.
  const both = B.requestGpuIds(board({ gpuChosen: only1, plannerChose: ['rtx', 'spark'] }))
  check(JSON.stringify(both) === '{"rtx":[1],"spark":[0]}', `every machine in force is named: ${JSON.stringify(both)}`)
  check(B.gpuRequest(null, ['rtx'], () => [0, 1]) === undefined, 'no choice sends nothing')
  check(B.gpuRequest({ rtx: [1] }, null, () => [0, 1]) === undefined, 'Planner pick names no machines and sends no choice')
  check(B.gpuRequest({ other: [1] }, ['rtx'], () => [0, 1]) === undefined, 'a choice on a machine not in force sends nothing')
}

// ── the URL keeps the choice exactly ───────────────────────────────────────
{
  const url = '/models/Qwen/Qwen3-4B?on=rtx,spark&gpus=rtx:1,0;spark:0'
  const route = R.parse(url)
  check(JSON.stringify(route.gpus) === '{"rtx":[0,1],"spark":[0]}', `parsed and sorted: ${JSON.stringify(route.gpus)}`)
  const out = R.href(route)
  check(out.includes('gpus=rtx:0,1;spark:0'), `written back readable: ${out}`)
  check(JSON.stringify(R.parse(out).gpus) === JSON.stringify(route.gpus), 'and it round-trips')
  check(R.parse('/models/x?gpus=rtx:a').gpus === null, 'an unreadable entry is dropped, never half-kept')
  check(R.parse('/models/x?gpus=rtx:0,x;b:1').gpus?.b?.[0] === 1 && !R.parse('/models/x?gpus=rtx:0,x;b:1').gpus?.rtx, 'a bad entry does not take a good one with it')
  check(R.parse('/cluster?gpus=rtx:0').gpus === null, 'only a model screen carries it')
  check(R.parse('/models/x?gpus=rtx:64').gpus === null, 'an index past the coordinator\'s 64 is dropped, not sent to be refused')
  check(R.gpuParam({ b: [2, 1], a: [0] }) === 'a:0;b:1,2', 'any build order spells one URL')
}

done()
