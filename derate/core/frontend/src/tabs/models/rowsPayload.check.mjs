import assert from 'node:assert/strict'
import { rowsPayload } from './rowsPayload.mjs'
import { load, report } from '../../check/harness.mjs'

const R = await load(import.meta.url, './rows.ts')
const { check, done } = report()
const empty = await rowsPayload(Response.json({ results: [] }), true)
check(R.hubRows(empty).length === 0, 'a successful empty search produces no invented Hub rows')
const hit = { origin: 'hub', model_id: 'publisher/qwen3' }
const populated = await rowsPayload(Response.json({ results: [hit] }), true)
check(R.hubRows(populated)[0].model_id === hit.model_id, 'a valid search still carries its Hub row to the consumer')
for (const status of [401, 403, 500, 503]) {
  await assert.rejects(rowsPayload(Response.json({ error: { message: 'refused' } }, { status }), true),
    new RegExp(String(status)))
  check(true, `HTTP ${status} cannot masquerade as an empty successful search`)
}
for (const payload of [null, {}, { error: 'refused' }, { results: null }, { results: {} }]) {
  await assert.rejects(rowsPayload(Response.json(payload), true), /results array/)
  check(true, `malformed search envelope refuses: ${JSON.stringify(payload)}`)
}
await assert.rejects(rowsPayload(new Response('{', { status: 503 }), true), /503/)
check(true, 'an HTTP failure is rejected before its malformed body is parsed')
check(Array.isArray(await rowsPayload(Response.json([]))), 'non-search row sources retain their array payloads')
done()
