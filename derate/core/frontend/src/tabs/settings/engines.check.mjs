// Gate on engines.ts: the four states of an engine card, roll back disabled
// while pinning, the platform text for the three cc shapes, the one date
// format and the drift sentence. Hermetic: the payloads below are built to
// the `GET /api/engines` contract.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { load, report, PY_ROOT } from '../../check/harness.mjs'

const M = await load(import.meta.url, './engines.ts')
const { check, done } = report()

const row = (id, platform, present_on = []) => ({
  id,
  image: `ghcr.io/x/${id}`,
  platform: { os: 'linux', accel: 'cuda', arch: 'arm64', cc_min: 12.1, cc_max: 12.1, ...platform },
  note: '',
  present_on,
})
const pin = (id, engine_version = '0.28.1rc1') => ({
  id,
  image: `ghcr.io/x/${id}`,
  digest: 'sha256:abc',
  engine_version,
  platforms: ['linux/arm64/cuda/12.1'],
  verified_at: '2026-12-04T10:00:00+00:00',
})
const base = {
  name: 'vllm',
  pinned: null,
  previous: null,
  rows: [row('vllm-audio-latest', {}, ['spark-01']), row('upstream-latest', { arch: 'amd64', cc_min: 7.0, cc_max: 12.0 })],
  job: null,
  problems: [],
  deployments: [],
}

const unpinned = M.engineState(base)
check(unpinned.status === 'unpinned', 'no pin, no job: unpinned')
check(unpinned.headline === 'Not pinned: launches use the first catalog row for each machine', `unpinned headline (${unpinned.headline})`)
check(unpinned.canRollback === false && unpinned.detail === null, 'nothing to roll back to')
check(unpinned.rows[0].presentOn === 1 && unpinned.rows[1].presentOn === 0, 'present_on counted')

const pinned = M.engineState({ ...base, pinned: pin('vllm-audio-latest'), previous: pin('upstream-latest', '0.11.0') })
check(pinned.status === 'pinned', 'pinned')
check(pinned.headline === 'Pinned to vllm-audio-latest (0.28.1rc1) since 4 Dec 2026 10:00', `pinned headline (${pinned.headline})`)
check(M.shortDate('2026-12-04T11:56:03+00:00') === '4 Dec 2026 11:56', 'shortDate carries the UTC time')
check(M.shortDate('yesterday') === 'yesterday', 'an unparsable date is shown raw')
check(pinned.canRollback === true, 'a previous pin can be rolled back to')
check(pinned.rows[0].isCurrent && !pinned.rows[0].isPrevious && pinned.rows[1].isPrevious, 'rows know current and previous')

const running = {
  state: 'running',
  step: 'pulling',
  row_id: 'upstream-v0.11.0',
  per_node: {
    a: { state: 'done', layers_done: 12, layers_total: 12, error: null },
    b: { state: 'running', layers_done: 3, layers_total: 12, error: null },
    c: { state: 'running', layers_done: null, layers_total: null, error: null },
  },
  error: null,
  started_at: '2026-12-04T10:00:00+00:00',
  finished_at: null,
}
const pinning = M.engineState({ ...base, pinned: pin('vllm-audio-latest'), previous: pin('upstream-latest'), job: running })
check(pinning.status === 'pinning', 'a running job is pinning')
check(pinning.headline === 'Pinning upstream-v0.11.0: pulling on 1 of 3 nodes…', `pinning headline (${pinning.headline})`)
check(pinning.canRollback === false, 'roll back is off while a job runs')
check(M.nodeProgress('b', running.per_node.b) === 'b: pulling 3/12 layers', 'per-node pull progress')
check(M.nodeProgress('a', running.per_node.a) === 'a: done', 'a finished node reads its state')
check(M.nodeProgress('d', { state: 'failed', layers_done: null, layers_total: null, error: 'manifest unknown' }) === 'd: skipped: manifest unknown', 'an error is named')

const failed = M.engineState({ ...base, job: { ...running, state: 'failed', error: 'the image rejects --kv-cache-memory-bytes', finished_at: '2026-12-04T10:01:00+00:00' } })
check(failed.status === 'failed' && failed.headline === 'Pin failed', 'a failed job is failed')
check(failed.detail === 'the image rejects --kv-cache-memory-bytes', 'detail is the job error')
check(M.engineState({ ...base, job: { ...running, state: 'done' } }).status === 'unpinned', 'a done job defers to the pin')

check(M.platformText({ os: 'linux', arch: 'arm64', accel: 'cuda', cc_min: 12.1, cc_max: 12.1 }) === 'arm64/cuda sm12.1', 'equal cc is one sm')
check(M.platformText({ os: 'linux', arch: 'amd64', accel: 'cuda', cc_min: 7.0, cc_max: 12.0 }) === 'amd64/cuda sm7–12', 'a range is min–max')
check(M.platformText({ os: 'linux', arch: null, accel: 'cpu', cc_min: null, cc_max: null }) === 'any/cpu', 'null arch is any, no cc')

const drift = M.driftedDeployments({ ...base, pinned: pin('a', '0.2'), deployments: [{ deployment_id: 'd1', engine_version: '0.1' }, { deployment_id: 'd2', engine_version: '0.2' }] })
check(drift.length === 1 && drift[0].deployment_id === 'd1', 'only a differing version drifts')
check(M.driftedDeployments({ ...base, deployments: [{ deployment_id: 'd1', engine_version: 'unpinned' }] }).length === 0, 'no pin, nothing drifts')
check(M.driftedDeployments({ ...base, pinned: pin('a', '0.2'), deployments: [{ deployment_id: 'd1', engine_version: null }] }).length === 1, 'a pre-pin launch drifts once a pin exists')
check(M.versionText(null) === 'no pin' && M.versionText('unpinned') === 'no pin' && M.versionText('0.2') === '0.2', 'null and the recorded "unpinned" both read no pin')
check(M.driftLine('d-615d0e05', null, '0.27.1') === 'd-615d0e05: launched before any pin; now pinned 0.27.1', 'a pre-pin launch drift line')
check(M.driftLine('d-615d0e05', 'unpinned', '0.27.1') === 'd-615d0e05: launched before any pin; now pinned 0.27.1', 'the recorded sentinel is a pre-pin launch too')
check(M.driftLine('d-615d0e05', '0.26.0', '0.27.1') === 'd-615d0e05: launched on 0.26.0; now pinned 0.27.1', 'a versioned drift line')

// Find versions: "could run on" matches the architecture only, and an
// unstated one matches nothing; a CUDA image needs a CUDA machine.
const nodes = [
  { node_id: 'spark-01', platform: 'linux/arm64/cuda/12.1', refusal: null },
  { node_id: 'box-3090', platform: 'linux/amd64/cuda/8.6', refusal: null },
  { node_id: 'pi', platform: 'linux/arm64/cpu', refusal: null },
  { node_id: 'gone', platform: null, refusal: 'unreachable' },
]
check(M.machinesFor({ arches: ['amd64', 'arm64'], accel: 'cuda' }, nodes).join() === 'spark-01,box-3090', 'a multi-arch CUDA image could run on both CUDA machines')
check(M.machinesFor({ arches: ['arm64'], accel: 'cpu' }, nodes).join() === 'spark-01,pi', 'a CPU image runs on any machine of its arch')
check(M.machinesFor({ arches: null, accel: 'cuda' }, nodes).length === 0, 'an unstated architecture matches nothing')
check(M.downloadText(11_513_885_988) === '11.5 GB' && M.downloadText(null) === null, 'download size, or nothing when not stated')
check(M.engineState({ ...base, rows: [{ ...row('mine'), shipped: false }] }).rows[0].shipped === false, 'an operator row is not shipped')
// Find versions offers exactly the engines the server has an upstream for.
const upstream = readFileSync(join(PY_ROOT, 'backend/models/Drate_infrince/upstream.py'), 'utf8')
const table = upstream.slice(upstream.indexOf('UPSTREAM: dict'))
const served = [...table.slice(0, table.indexOf('\n}')).matchAll(/^ {4}"(\w+)": Upstream\(/gm)].map((x) => x[1])
check(served.length > 0 && [...M.SEARCHABLE].sort().join() === served.sort().join(), `Find versions searches ${served.join(', ')}`)

done()
