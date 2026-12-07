import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { TestContext } from 'node:test';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { LocalDatabase } from './localDatabase.ts';
import { LocalStore, LocalStoreError, MAX_TURN_STEPS } from './localStore.ts';
import { LocalUploads } from './localUploads.ts';
import { branchUI, modelContext } from './localChatContext.ts';

function workspace(t: TestContext) {
  const directory = mkdtempSync(join(tmpdir(), 'cadam-store-'));
  const database = new LocalDatabase(directory);
  const store = new LocalStore(database);
  t.after(() => { database.close(); rmSync(directory, { recursive: true, force: true }); });
  const project = store.createConversation({ id: randomUUID(), title: 'Plate', settings: { model: 'provider/exact/id' } });
  return { directory, database, store, project };
}
function user(parent: string | null = null) {
  return { id: randomUUID(), role: 'user' as const, parent_message_id: parent, parts: [{ type: 'text', text: 'Make a plate' }], metadata: {} };
}
function status(expected: number) {
  return (error: unknown) => error instanceof LocalStoreError && error.status === expected;
}
test('owner, timestamps and branches are server authoritative and rollback cross-project writes', (t) => {
  const { store, project } = workspace(t);
  const other = store.createConversation({ id: randomUUID(), title: 'Other' });
  const root = store.insertMessage(project.id, user());
  assert.equal(project.user_id, store.database.ownerId);
  assert.ok(Number.isFinite(Date.parse(project.created_at)));
  assert.throws(() => store.insertMessage(other.id, user(root.id)), status(400));
  assert.equal(store.listMessages(other.id).length, 0);
  assert.throws(() => store.patchConversation(other.id, { title: 'Should roll back', current_message_leaf_id: root.id }), status(400));
  assert.equal(store.getConversation(other.id).title, 'Other');
  const a = store.insertMessage(project.id, user(root.id));
  const b = store.insertMessage(project.id, user(root.id));
  assert.deepEqual(store.getBranch(project.id, a.id).map((item) => item.id), [root.id, a.id]);
  assert.deepEqual(store.getBranch(project.id, b.id).map((item) => item.id), [root.id, b.id]);
  assert.throws(() => store.getBranch(other.id, a.id), status(404));
  assert.throws(() => store.insertMessage(project.id, { ...user(), parent_message_id: randomUUID() }), status(404));
  assert.equal(store.listMessages(project.id).length, 3);
});
test('identical insertion is idempotent without moving a newer leaf; conflicting contents are 409', (t) => {
  const { store, project } = workspace(t);
  const input = user();
  const first = store.insertMessage(project.id, input);
  const next = store.insertMessage(project.id, user(first.id));
  assert.deepEqual(store.insertMessage(project.id, input), first);
  assert.equal(store.getConversation(project.id).current_message_leaf_id, next.id);
  assert.equal(store.listMessages(project.id).length, 2);
  assert.throws(() => store.insertMessage(project.id, { ...input, parts: [{ type: 'text', text: 'Different' }] }), status(409));
});
test('settings and message metadata merge without losing originalCode, selected model or ratings', (t) => {
  const { store, project } = workspace(t);
  store.patchConversation(project.id, { settings: { suggestions: ['Widen it'] } });
  assert.deepEqual(store.getConversation(project.id).settings, { model: 'provider/exact/id', suggestions: ['Widen it'] });
  const message = store.insertMessage(project.id, { ...user(), metadata: { originalCode: 'width=40;', model: 'provider/exact/id' } });
  store.patchMessage(project.id, message.id, { rating: 1 });
  store.patchMessage(project.id, message.id, { metadata: { extra: 'retained' }, parts: [{ type: 'text', text: 'Edited' }] });
  const saved = store.listMessages(project.id)[0]!;
  assert.deepEqual(saved.metadata, { originalCode: 'width=40;', model: 'provider/exact/id', extra: 'retained' });
  assert.equal(saved.rating, 1);
  assert.equal(store.listConversations()[0]!.first_message.text, 'Edited');
});
test('malformed inputs cannot mutate stored state', (t) => {
  const { store, project } = workspace(t);
  assert.throws(() => store.patchConversation(project.id, { user_id: randomUUID() } as never), status(400));
  assert.throws(() => store.insertMessage(project.id, { ...user(), parts: [{ type: 'text' }] } as never), status(400));
  assert.throws(() => store.getConversation('../outside'), status(400));
  assert.throws(() => store.getConversation(randomUUID()), status(404));
  assert.equal(store.listMessages(project.id).length, 0);
});
test('turn snapshot survives model changes, reserves assistant ID, rejects stale tool writes and active conflicts', (t) => {
  const { store, project } = workspace(t);
  const root = store.insertMessage(project.id, user());
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'provider/exact/id', parent_message_id: root.id });
  const assistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: root.id, parts: [], metadata: { model: turn.model } }, { turnId: turn.id, turnStep: turn.steps });
  assert.throws(() => store.startTurn(project.id, { id: randomUUID(), model: 'new', parent_message_id: root.id }), status(409));
  assert.throws(() => store.insertMessage(project.id, user(root.id)), status(409));
  store.patchConversation(project.id, { settings: { model: 'different/model' } });
  store.setTurnState(project.id, turn.id, 'awaiting_tool');
  const continued = store.continueTurn(project.id, turn.id);
  assert.equal(continued.model, 'provider/exact/id');
  assert.equal(continued.steps, 2);
  const resolved = [{ type: 'tool-build_parametric_model', toolCallId: 'call', state: 'output-available', output: { status: 'success' } }];
  assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: resolved }), status(409));
  store.patchMessage(project.id, assistant.id, { parts: resolved, turnId: turn.id, turnStep: continued.steps });
  store.setTurnState(project.id, turn.id, 'completed');
  const next = store.startTurn(project.id, { id: randomUUID(), model: 'different/model', parent_message_id: assistant.id });
  assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: resolved, turnId: next.id, turnStep: next.steps }), status(409));
  assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: resolved, turnId: turn.id, turnStep: continued.steps }), status(409));
});
test('Stop aborts inference and late tools, continuations, assistant writes cannot mutate the cancelled turn', (t) => {
  const { store, project } = workspace(t);
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: null });
  const assistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: null, parts: [] }, { turnId: turn.id, turnStep: turn.steps });
  const controller = new AbortController();
  store.registerTurnAbort(project.id, turn.id, controller);
  store.cancelTurn(project.id, turn.id);
  store.cancelTurn(project.id, turn.id);
  assert.equal(controller.signal.aborted, true);
  assert.equal(store.getTurn(project.id, turn.id).state, 'cancelled');
  assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: [], turnId: turn.id, turnStep: turn.steps }), status(409));
  assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: [] }), status(409));
  assert.throws(() => store.continueTurn(project.id, turn.id), status(409));
  assert.throws(() => store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: assistant.id, parts: [] }), status(409));
  assert.equal(store.listMessages(project.id).length, 1);
});
test('whole-turn step ceiling persists its failed state instead of resetting on continuation', (t) => {
  const { store, project } = workspace(t);
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: null });
  for (let step = 1; step < MAX_TURN_STEPS; step++) {
    store.setTurnState(project.id, turn.id, 'awaiting_tool');
    assert.equal(store.continueTurn(project.id, turn.id).steps, step + 1);
  }
  store.setTurnState(project.id, turn.id, 'awaiting_tool');
  assert.throws(() => store.continueTurn(project.id, turn.id), status(409));
  assert.equal(store.getTurn(project.id, turn.id).state, 'failed');
  assert.equal(store.getTurn(project.id, turn.id).steps, MAX_TURN_STEPS);
  assert.ok(store.startTurn(project.id, { id: randomUUID(), model: 'new', parent_message_id: null }));
});
test('restart recovery preserves owner and projects while freeing interrupted turns', (t) => {
  const { directory, database, store, project } = workspace(t);
  const root = store.insertMessage(project.id, user());
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: root.id });
  store.setTurnState(project.id, turn.id, 'awaiting_tool');
  const reopened = new LocalDatabase(directory);
  t.after(() => reopened.close());
  const afterRestart = new LocalStore(reopened);
  afterRestart.recoverInterruptedTurns();
  assert.equal(reopened.ownerId, database.ownerId);
  assert.equal(afterRestart.getTurn(project.id, turn.id).state, 'failed');
  assert.equal(afterRestart.getConversation(project.id).current_message_leaf_id, root.id);
  assert.ok(afterRestart.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: root.id }));
});
test('restoration copies only an existing completed same-project sibling and retains Reset metadata', (t) => {
  const { store, project } = workspace(t);
  const root = store.insertMessage(project.id, user());
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'exact/model', parent_message_id: root.id });
  const input = { id: randomUUID(), role: 'assistant' as const, parent_message_id: root.id,
    parts: [{ type: 'text', text: 'Completed artifact' }], metadata: { originalCode: 'width=40;', model: turn.model } };
  const source = store.insertMessage(project.id, input, { turnId: turn.id, turnStep: turn.steps });
  assert.throws(() => store.insertMessage(project.id, { ...input, id: randomUUID() }), status(409));
  store.setTurnState(project.id, turn.id, 'completed');
  const restored = store.insertMessage(project.id, { ...input, id: randomUUID() });
  assert.equal(restored.parent_message_id, source.parent_message_id);
  assert.deepEqual(restored.parts, source.parts);
  assert.deepEqual(restored.metadata, source.metadata);
  assert.equal(store.getConversation(project.id).current_message_leaf_id, restored.id);
  assert.throws(() => store.insertMessage(project.id, { ...input, id: randomUUID(), parts: [{ type: 'text', text: 'Fabricated' }] }), status(409));
  const other = store.createConversation({ id: randomUUID(), title: 'Other' });
  assert.throws(() => store.insertMessage(other.id, { ...input, id: randomUUID(), parent_message_id: null }), status(409));
});
test('an active turn prevents branch switching while allowing next-turn model/settings changes', (t) => {
  const { store, project } = workspace(t);
  const first = store.insertMessage(project.id, user());
  const second = store.insertMessage(project.id, user(first.id));
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'old/model', parent_message_id: second.id });
  assert.throws(() => store.patchConversation(project.id, { current_message_leaf_id: first.id, title: 'Must roll back' }), status(409));
  assert.equal(store.getConversation(project.id).current_message_leaf_id, second.id);
  assert.equal(store.getConversation(project.id).title, 'Plate');
  store.patchConversation(project.id, { current_message_leaf_id: second.id, settings: { model: 'new/model' } });
  assert.equal(store.getTurn(project.id, turn.id).model, 'old/model');
});
test('History returns owned reference image IDs, not arbitrary URLs', (t) => {
  const { store, project } = workspace(t);
  const objectId = randomUUID();
  store.insertMessage(project.id, { ...user(), parts: [{ type: 'file', mediaType: 'image/png',
    url: `/cadam/api/conversations/${project.id}/uploads/reference/${objectId}` }] });
  assert.deepEqual(store.listConversations()[0]!.first_message.images, [objectId]);
});
test('browser output waits for complete server advertisement before continuation or terminal completion', (t) => {
  const { store, project } = workspace(t);
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'snapshot/model', parent_message_id: null });
  const assistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: null, parts: [] }, { turnId: turn.id, turnStep: turn.steps });
  const build = { type: 'tool-build_parametric_model', toolCallId: 'build', state: 'output-available', output: { status: 'success', message: 'Compiled' } };
  store.patchMessage(project.id, assistant.id, { parts: [build], turnId: turn.id, turnStep: turn.steps });
  assert.equal(store.getTurn(project.id, turn.id).state, 'running');
  store.setTurnState(project.id, turn.id, 'awaiting_tool');
  assert.equal(store.getTurn(project.id, turn.id).state, 'awaiting_tool');
  const continued = store.continueTurn(project.id, turn.id);
  assert.equal(continued.steps, 2);
  const pendingAnswer = { type: 'tool-answer_user', toolCallId: 'answer', state: 'input-available', input: { message: 'Plate ready' } };
  store.patchMessage(project.id, assistant.id, { parts: [build, pendingAnswer], turnId: turn.id, turnStep: continued.steps });
  assert.equal(store.getTurn(project.id, turn.id).state, 'running');
  store.patchMessage(project.id, assistant.id, { parts: [build, { ...pendingAnswer, state: 'output-available', output: { message: 'Plate ready' } }], turnId: turn.id, turnStep: continued.steps });
  assert.equal(store.getTurn(project.id, turn.id).state, 'running');
  store.setTurnState(project.id, turn.id, 'awaiting_tool');
  store.patchMessage(project.id, assistant.id, { parts: [build, { ...pendingAnswer, state: 'output-available', output: { message: 'Plate ready' } }], turnId: turn.id, turnStep: continued.steps });
  assert.equal(store.getTurn(project.id, turn.id).state, 'completed');
  assert.throws(() => store.continueTurn(project.id, turn.id), status(409));
});
test('resolving one of multiple pending tools does not permit premature continuation', (t) => {
  const { store, project } = workspace(t);
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: null });
  const pending = [
    { type: 'tool-build_parametric_model', toolCallId: 'one', state: 'input-available' },
    { type: 'tool-build_parametric_model', toolCallId: 'two', state: 'input-available' },
  ];
  const assistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: null, parts: pending }, { turnId: turn.id, turnStep: turn.steps });
  store.setTurnState(project.id, turn.id, 'awaiting_tool');
  store.patchMessage(project.id, assistant.id, { parts: [{ ...pending[0]!, state: 'output-available', output: { status: 'success' } }, pending[1]!], turnId: turn.id, turnStep: turn.steps });
  assert.equal(store.getTurn(project.id, turn.id).state, 'awaiting_tool');
  assert.throws(() => store.continueTurn(project.id, turn.id), status(409));
});
test('restart and cancellation resolve persisted pending tools without accepting late browser writes', (t) => {
  const { store, directory, project } = workspace(t);
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: null });
  const build = { type: 'tool-build_parametric_model', toolCallId: 'pending', state: 'input-available' };
  const completed = { type: 'tool-build_parametric_model', toolCallId: 'prior', state: 'output-available', output: { status: 'success' } };
  const assistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: null,
    parts: [completed, build], metadata: { originalCode: 'width=40;' } }, { turnId: turn.id, turnStep: turn.steps });
  const reopened = new LocalDatabase(directory);
  t.after(() => reopened.close());
  const afterRestart = new LocalStore(reopened);
  afterRestart.recoverInterruptedTurns();
  assert.equal(afterRestart.getTurn(project.id, turn.id).state, 'failed');
  const saved = afterRestart.listMessages(project.id)[0]!;
  assert.deepEqual(saved.parts[0], completed);
  assert.equal((saved.parts[1] as Record<string, unknown>).state, 'output-error');
  assert.equal(saved.metadata?.originalCode, 'width=40;');
  assert.throws(() => afterRestart.patchMessage(project.id, assistant.id, { parts: [completed], turnId: turn.id, turnStep: turn.steps }), status(409));
  const next = afterRestart.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: assistant.id });
  const nextAssistant = afterRestart.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: assistant.id, parts: [build] }, { turnId: next.id, turnStep: next.steps });
  afterRestart.cancelTurn(project.id, next.id);
  const cancelledMessage = afterRestart.listMessages(project.id).find((message) => message.id === nextAssistant.id)!;
  assert.equal((cancelledMessage.parts[0] as Record<string, unknown>).state, 'output-error');
  assert.throws(() => afterRestart.patchMessage(project.id, nextAssistant.id, { parts: [completed], turnId: next.id, turnStep: next.steps }), status(409));
});

test('failed and cancelled turns retain editable successful inputs without accepting late outputs', (t) => {
  for (const state of ['failed', 'cancelled'] as const) {
    const { store, project } = workspace(t);
    const turn = store.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: null });
    const artifact = { title: 'Plate', version: 'v1', code: 'width=40;cube([width,30,4]);' };
    const build = { type: 'tool-build_parametric_model', toolCallId: 'retained', state: 'output-available', input: artifact, output: { status: 'success', message: 'Compiled.' } };
    const pending = { type: 'tool-build_parametric_model', toolCallId: 'interrupted', state: 'input-available' };
    const assistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: null,
      parts: [build, pending], metadata: { originalCode: artifact.code } }, { turnId: turn.id, turnStep: turn.steps });
    if (state === 'failed') store.setTurnState(project.id, turn.id, state);
    else store.cancelTurn(project.id, turn.id);
    const saved = store.listMessages(project.id)[0]!;
    const edited = saved.parts.map((part) => part.type === build.type && 'toolCallId' in part && part.toolCallId === build.toolCallId
      ? { ...part, input: { ...artifact, code: 'width=50;cube([width,30,4]);' } } : part);
    const result = store.patchMessage(project.id, assistant.id, { parts: edited });
    assert.deepEqual(result.parts, edited);
    assert.equal(result.metadata?.originalCode, artifact.code);
    assert.equal(store.getTurn(project.id, turn.id).state, state);
    assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: edited, turnId: turn.id, turnStep: turn.steps }), status(409));
    assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: [edited[0]!] }), status(409));
    assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: [...edited].reverse() }), status(409));
    assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: [{ ...build, output: { status: 'success', message: 'late' } }, edited[1]!] }), status(409));
    assert.throws(() => store.patchMessage(project.id, assistant.id, { parts: [edited[0]!, { ...build, toolCallId: 'interrupted' }] }), status(409));
    assert.throws(() => store.patchMessage(project.id, assistant.id, { metadata: { originalCode: 'rewritten defaults' } }), status(409));
  }
});
test('restored assistant keeps its original owned inspection through repeated restoration and vision hydration', async (t) => {
  const { store, project } = workspace(t);
  const uploads = new LocalUploads(store, true);
  const root = store.insertMessage(project.id, user());
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: root.id });
  const assistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: root.id,
    parts: [{ type: 'tool-build_parametric_model', toolCallId: 'build', state: 'output-available',
      input: { title: 'Plate', version: 'v1', code: 'cube(4);' }, output: { status: 'success', message: 'Compiled.' } }],
    metadata: { originalCode: 'cube(4);' } }, { turnId: turn.id, turnStep: turn.steps });
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC', 'base64');
  uploads.put(project.id, 'inspection', assistant.id, png, { mimeType: 'image/png', filename: 'inspection.png', turnId: turn.id, turnStep: turn.steps });
  store.setTurnState(project.id, turn.id, 'completed');
  const restoreInput = { id: randomUUID(), role: 'assistant' as const, parent_message_id: root.id,
    parts: assistant.parts, metadata: assistant.metadata! };
  const restored = store.insertMessage(project.id, restoreInput);
  assert.equal(restored.metadata?.inspectionObjectId, assistant.id);
  assert.deepEqual(store.insertMessage(project.id, restoreInput), restored);
  const twice = store.insertMessage(project.id, { ...restoreInput, id: randomUUID(), metadata: restored.metadata! });
  assert.equal(twice.metadata?.inspectionObjectId, assistant.id);
  const calls: string[] = [];
  const context = await modelContext(branchUI(store.getBranch(project.id, twice.id)), project.id, {
    get: (conversationId, kind, id) => { calls.push(`${conversationId}/${kind}/${id}`); return uploads.get(conversationId, kind, id); },
  }, true);
  assert.deepEqual(calls, [`${project.id}/inspection/${assistant.id}`]);
  assert.equal(context.at(-1)?.role, 'user');
  assert.throws(() => store.patchMessage(project.id, twice.id, { metadata: { inspectionObjectId: randomUUID() } }), status(409));
  uploads.remove(project.id, 'inspection', assistant.id);
  await assert.rejects(modelContext(branchUI(store.getBranch(project.id, twice.id)), project.id, uploads, true), /inspection image is missing/);
});
test('cancel and delete abort a chat registered through another repository instance only for the same database', (t) => {
  const first = workspace(t);
  const secondDatabase = new LocalDatabase(first.directory);
  t.after(() => secondDatabase.close());
  const middlewareStore = new LocalStore(secondDatabase);
  const unrelated = workspace(t);
  const turnId = randomUUID();
  const turn = first.store.startTurn(first.project.id, { id: turnId, model: 'model', parent_message_id: null });
  const other = unrelated.store.startTurn(unrelated.project.id, { id: turnId, model: 'model', parent_message_id: null });
  const controller = new AbortController();
  const unrelatedController = new AbortController();
  first.store.registerTurnAbort(first.project.id, turn.id, controller);
  const unregisterOther = unrelated.store.registerTurnAbort(unrelated.project.id, other.id, unrelatedController);
  middlewareStore.cancelTurn(first.project.id, turn.id);
  assert.equal(controller.signal.aborted, true);
  assert.equal(unrelatedController.signal.aborted, false);
  unregisterOther();
  const next = first.store.startTurn(first.project.id, { id: randomUUID(), model: 'model', parent_message_id: null });
  const deleting = new AbortController();
  first.store.registerTurnAbort(first.project.id, next.id, deleting);
  middlewareStore.tombstoneConversation(first.project.id);
  assert.equal(deleting.signal.aborted, true);
});
