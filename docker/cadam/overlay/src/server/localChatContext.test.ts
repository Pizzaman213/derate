import assert from 'node:assert/strict';
import { test } from 'node:test';
import { randomUUID } from 'node:crypto';
import type { AppUIMessage } from '../../shared/chatAi.ts';
import type { UploadKind, UploadMetadata } from '../../shared/localApi.ts';
import { modelContext } from './localChatContext.ts';
import { cadSystemPrompt } from './localCadPrompt.ts';

const conversationId = randomUUID();
const referenceId = randomUUID();
const assistantId = randomUUID();
const image = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==', 'base64');
function file(kind: UploadKind, id: string) {
  const metadata: UploadMetadata = { id, conversation_id: conversationId, kind, mime_type: 'image/png', original_name: 'image.png', size: image.length, created_at: new Date().toISOString() };
  return { metadata, bytes: image };
}
const user: AppUIMessage = { id: randomUUID(), role: 'user', parts: [{ type: 'text', text: 'Make a plate.' }] };
const build: AppUIMessage = { id: assistantId, role: 'assistant', parts: [{ type: 'tool-build_parametric_model', toolCallId: 'build', state: 'output-available',
  input: { title: 'Plate', version: 'v1', code: 'width=40; cube([width,30,4]);' },
  output: { status: 'success', message: 'Compiled.', inspection: { imageAttached: true, views: ['ISO', 'TOP'] } } }] };

test('vision off rejects image-bearing branches rather than dropping image references', async () => {
  let reads = 0;
  await assert.rejects(modelContext([{ ...user, parts: [{ type: 'file', mediaType: 'image/png', url: `/cadam/api/conversations/${conversationId}/uploads/reference/${referenceId}` }] }], conversationId,
    { get: () => { reads++; return file('reference', referenceId); } }, false), /contains image references/);
  assert.equal(reads, 0);
});
test('text mode keeps compiler tool outputs text-only and does not load or claim inspection images', async () => {
  const payload = await modelContext([user, build], conversationId, { get: () => { throw new Error('must not read'); } }, false);
  const tool = payload.find((message) => message.role === 'tool');
  assert.ok(tool);
  assert.match(JSON.stringify(tool), /OpenSCAD compilation succeeded/);
  assert.doesNotMatch(JSON.stringify(payload), /data:image|imageAttached|inspection image attached/);
  assert.match(cadSystemPrompt(false), /NOT inspection images/);
});
test('vision conversion inserts latest inspection as ephemeral user image after text-only tool result', async () => {
  const original = structuredClone([user, build]);
  const calls: string[] = [];
  const payload = await modelContext(original, conversationId, { get: (_conversationId, kind, id) => { calls.push(`${kind}:${id}`); return file(kind, id); } }, true);
  assert.deepEqual(calls, [`inspection:${assistantId}`]);
  assert.deepEqual(original, [user, build]);
  assert.equal(payload.at(-1)?.role, 'user');
  assert.match(JSON.stringify(payload.at(-1)), /Multi-view inspection render/);
  assert.match(JSON.stringify(payload.at(-1)), /image/);
  const tool = payload.find((message) => message.role === 'tool');
  assert.doesNotMatch(JSON.stringify(tool), /image-data|image-url/);
});
test('missing required inspection is actionable, never silently omitted or claimed attached', async () => {
  await assert.rejects(modelContext([user, build], conversationId, { get: () => { throw new Error('missing'); } }, true), /inspection image is missing/);
});
test('external, data and cross-project image URLs are refused without arbitrary fetches', async () => {
  for (const url of ['https://example.com/image.png', 'data:image/png;base64,AA==', `/cadam/api/conversations/${randomUUID()}/uploads/reference/${referenceId}`]) {
    await assert.rejects(modelContext([{ ...user, parts: [{ type: 'file', mediaType: 'image/png', url }] }], conversationId, { get: () => { throw new Error('must not load'); } }, true), /must be uploaded to this project/);
  }
});
test('reference image hydration uses owned upload MIME and bytes instead of the stored URL content', async () => {
  const payload = await modelContext([{ ...user, parts: [{ type: 'file', mediaType: 'image/jpeg', url: `/cadam/api/conversations/${conversationId}/uploads/reference/${referenceId}` }] }], conversationId,
    { get: (_conversationId, kind, id) => file(kind, id) }, true);
  assert.match(JSON.stringify(payload), /image\/png/);
  assert.doesNotMatch(JSON.stringify(payload), /image\/jpeg/);
});
test('missing uploaded STL refuses generation rather than inventing a reference', async () => {
  await assert.rejects(modelContext([{ ...user, parts: [{ type: 'data-mesh-context', data: { meshId: randomUUID(), fileType: 'stl', filename: 'plate.stl' } }] }], conversationId,
    { get: () => { throw new Error('missing'); } }, false), /attached STL is missing/);
});
test('restored inspection metadata is an opaque owned UUID, never a URL or external image', async () => {
  for (const inspectionObjectId of ['https://outside.example/image.png', 'data:image/png;base64,AA==', '../inspection']) {
    await assert.rejects(modelContext([{ ...build, id: randomUUID(), metadata: { inspectionObjectId } }], conversationId,
      { get: () => { throw new Error('must not read arbitrary references'); } }, true), /inspection reference is invalid/);
  }
  const originalId = randomUUID();
  const calls: string[] = [];
  await modelContext([{ ...build, id: randomUUID(), metadata: { inspectionObjectId: originalId } }], conversationId,
    { get: (projectId, kind, id) => { calls.push(`${projectId}/${kind}/${id}`); return file(kind, id); } }, true);
  assert.deepEqual(calls, [`${conversationId}/inspection/${originalId}`]);
});
