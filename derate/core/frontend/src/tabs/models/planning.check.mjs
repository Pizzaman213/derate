// requires: browser
// Only this mounted transition check uses a fixture API; strict screens use a real coordinator.
import { build } from 'esbuild'
import { createServer } from 'node:http'
import { chromium } from 'playwright-core'
import { findBrowser } from '../../check/browser.mjs'
import { load, report } from '../../check/harness.mjs'

const { check, done } = report()
const { planEligibility, rankRefusal } = await load(import.meta.url, './board.ts')
const gpu = { node_id: 'gpu', hostname: 'gpu', addressable_memory: 16 * 2 ** 30, gpu_name: 'Fixture GPU', device_class: 'discrete', gpus: [], healthy: true }
const cpu = { ...gpu, node_id: 'cpu', hostname: 'cpu', addressable_memory: 0, device_class: 'cpu' }
const cluster = { nodes: [gpu, cpu].map((profile) => ({ profile })) }
check(planEligibility(null, {}) === undefined, 'unresolved cluster is unknown, not an empty refusal')
check(planEligibility(cluster, { node_ids: ['cpu'] }).includes(rankRefusal('vllm', 0, false)), 'selected incompatible rows use the board explanation for the actual default request runtime')
check(planEligibility(cluster, { runtime: 'llamacpp', node_ids: ['cpu'] }) === null, 'an explicit host runtime accepts CPU hardware')
check(planEligibility(cluster, { node_ids: [] }) !== null, 'an explicitly empty selection cannot borrow unselected hardware')

const compiled = await build({ entryPoints: [new URL('./planning.fixture.tsx', import.meta.url).pathname], bundle: true,
  write: false, jsx: 'automatic', define: { 'process.env.NODE_ENV': '"production"' }, logLevel: 'warning' })
const server = createServer((request, response) => {
  response.setHeader('Content-Type', request.url === '/fixture.js' ? 'text/javascript' : 'text/html')
  response.end(request.url === '/fixture.js' ? compiled.outputFiles[0].text
    : '<!doctype html><div id="root"></div><script src="/fixture.js"></script>')
})
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
const browser = await chromium.launch({ executablePath: findBrowser().path, headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage()
const errors = []
page.on('pageerror', (error) => errors.push(error.message))
let nodes = []
let releaseCluster
let holdCluster = true
let releasePlan
let holdPlan = false
const calls = []
const unexpected = []
const approved = { plan: { node_ids: ['gpu'] }, fit: { verdict: 'fits' }, serve: { allowed: true } }
await page.route('**/api/**', async (route) => {
  const path = new URL(route.request().url()).pathname
  let json
  if (path === '/api/cluster') {
    if (holdCluster) await new Promise((resolve) => { releaseCluster = resolve })
    json = { nodes, links: [], coordinator: null, cluster_id: 'fixture' }
  } else if (path === '/api/plan') {
    calls.push(route.request().postDataJSON())
    if (holdPlan) await new Promise((resolve) => { releasePlan = resolve })
    json = approved
  } else if (path === '/api/deployments') json = []
  else if (path === '/api/topology') json = { nodes: [], edges: [] }
  else if (path === '/api/storage') json = { nodes: [] }
  else if (path === '/api/memory') json = { nodes: [] }
  else if (path === '/api/profiles') json = { profiles: [] }
  else if (path === '/api/models/detail') json = { model_id: 'fixture/model', modality: 'text' }
  else if (path === '/api/models/variants') json = { variants: [] }
  else { unexpected.push(path); return route.fulfill({ status: 404, json: { error: 'unexpected fixture request' } }) }
  await route.fulfill({ json })
})
const state = () => page.locator('output').textContent().then(JSON.parse)
const settled = (predicate) => page.waitForFunction(predicate)
const serve = page.getByRole('button', { name: 'Serve', exact: true })
try {
  await page.goto(`http://127.0.0.1:${server.address().port}/models/fixture/model`)
  await page.locator('output').waitFor()
  await page.waitForTimeout(600)
  check(calls.length === 0 && (await state()).error === null && await serve.isDisabled(), 'loading cluster issues no plan, no invented error, and cannot Serve')
  holdCluster = false; releaseCluster()
  await settled(() => JSON.parse(document.querySelector('output').textContent).error?.startsWith('No eligible nodes'))
  await page.waitForTimeout(600)
  check(calls.length === 0 && await serve.isDisabled(), 'loaded empty cluster refuses without POST /api/plan')
  nodes = [gpu, cpu]
  await page.getByRole('button', { name: 'Refresh cluster' }).click()
  await settled(() => !document.querySelector('button:last-of-type').disabled)
  check(calls.length === 1 && calls[0].model_id === 'fixture/model', 'eligible hardware reaches the real HTTP plan client and enables Serve')
  holdPlan = true
  await page.getByRole('button', { name: 'Replan', exact: true }).click()
  await page.waitForRequest((request) => new URL(request.url()).pathname === '/api/plan')
  nodes = []
  await page.getByRole('button', { name: 'Refresh cluster' }).click()
  await settled(() => JSON.parse(document.querySelector('output').textContent).error?.startsWith('No eligible nodes'))
  check(await serve.isDisabled() && !(await state()).approved && !(await state()).checking, 'loss of eligibility clears prior approval while a replacement request is pending')
  const response = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/plan')
  releasePlan(); await response; await page.waitForTimeout(100)
  check(await serve.isDisabled() && !(await state()).approved && calls.length === 2, 'late approved response cannot restore Serve or trigger an empty-cluster plan')
  holdPlan = false; nodes = [gpu, cpu]
  await page.getByRole('button', { name: 'Refresh cluster' }).click()
  await settled(() => !document.querySelector('button:last-of-type').disabled)
  check(calls.length === 3, 'restoring eligibility resumes planning')
  await page.getByRole('button', { name: 'Select CPU', exact: true }).click()
  await settled(() => JSON.parse(document.querySelector('output').textContent).error?.startsWith('Planning runtime: vllm.'))
  await page.getByRole('button', { name: 'Select llamacpp', exact: true }).click()
  await page.waitForTimeout(600)
  check(calls.length === 3 && await serve.isDisabled(), 'unselected GPU and selected launch runtime cannot override the actual request hardware prerequisite')
  await page.getByRole('button', { name: 'Select all', exact: true }).click()
  await settled(() => !document.querySelector('button:last-of-type').disabled)
  check(calls.length === 4 && calls.every((body) => !('runtime' in body)), 'returning to all rows resumes the unchanged plan payload')
  check(errors.length === 0 && unexpected.length === 0, `mounted hook has no runtime errors or unexpected requests: ${[...errors, ...unexpected].join('; ')}`)
} finally {
  await browser.close()
  await new Promise((resolve) => server.close(resolve))
}
done()
