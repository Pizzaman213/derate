import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import type { AppUIMessage } from '../../shared/chatAi.ts';
import { getBuildParametricModelOutput } from '../../shared/parametricParts.ts';
import { LocalDatabase } from './localDatabase.ts';
import { LocalStore, MAX_TURN_STEPS } from './localStore.ts';
import { persistTurnResponse, reserveTurn, safeModelError } from './localChatTurn.ts';
import { selectCatalogModel } from './localChatAux.ts';

function workspace(t: TestContext) {
  const directory = mkdtempSync(join(tmpdir(), 'cadam-chat-'));
  const database = new LocalDatabase(directory);
  t.after(() => { database.close(); rmSync(directory, { recursive: true, force: true }); });
  const store = new LocalStore(database);
  const conversation = store.createConversation({ id: randomUUID(), title: 'Plate', settings: { model: 'provider/model/exact' } });
  const user = store.insertMessage(conversation.id, { id: randomUUID(), role: 'user', parent_message_id: null, parts: [{ type: 'text', text: 'Make a plate' }] });
  const reserved = reserveTurn(store, conversation.id, user.id, 'provider/model/exact');
  const saved = () => store.listMessages(conversation.id).find((message) => message.id === reserved.assistantId)!;
  return { store, conversation, reserved, saved };
}
const artifact = { title: 'Plate', version: 'v1', code: 'width=40; cube([width,30,4]);' };
function build(id: string, resolved = false): AppUIMessage['parts'][number] {
  return resolved ? { type: 'tool-build_parametric_model', toolCallId: id, state: 'output-available', input: artifact, output: { status: 'success', message: 'Compiled.' } }
    : { type: 'tool-build_parametric_model', toolCallId: id, state: 'input-available', input: artifact };
}
function response(id: string, parts: AppUIMessage['parts']): AppUIMessage { return { id, role: 'assistant', parts }; }

test('fresh browser compile winning onFinish keeps resolved artifact and stable reserved ID', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  assert.equal(saved().id, reserved.assistantId);
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [build('call', true)], metadata: { originalCode: artifact.code } });
  persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, [build('call')]), false);
  assert.deepEqual(getBuildParametricModelOutput(saved().parts), artifact);
  assert.equal(saved().metadata?.originalCode, artifact.code);
  assert.equal(store.getTurn(conversation.id, reserved.turn.id).state, 'awaiting_tool');
});
test('continuation snapshot ignores a later selection and delayed previous callback cannot overwrite next step', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [build('one', true)] });
  persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, [build('one')]), false);
  store.patchConversation(conversation.id, { settings: { model: 'new/model' } });
  const next = reserveTurn(store, conversation.id, reserved.assistantId, 'new/model', reserved.turn.id);
  assert.equal(next.turn.model, reserved.turn.model);
  assert.equal(next.assistantId, reserved.assistantId);
  assert.equal(next.turn.steps, 2);
  assert.equal(persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, [build('one')]), false), 'stale');
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: next.turn.id, turnStep: next.turn.steps, parts: [build('one', true), build('two', true)] });
  persistTurnResponse(store, next.turn, next.assistantId, response(next.assistantId, [build('one', true), build('two')]), true);
  assert.deepEqual(saved().parts, [build('one', true), build('two', true)]);
});
test('continuation saves unseen pending build and answer calls for interrupted-tool recovery', (t) => {
  const pendingCalls: AppUIMessage['parts'] = [
    build('new-build'),
    { type: 'tool-answer_user', toolCallId: 'new-answer', state: 'input-available', input: { message: 'Done.' } },
  ];
  for (const pendingCall of pendingCalls) {
    const { store, conversation, reserved, saved } = workspace(t);
    const completed = build('completed', true);
    store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [completed] });
    persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, [build('completed')]), false);
    const next = reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id);
    const pendingResponse = response(next.assistantId, [completed, pendingCall]);
    assert.equal(persistTurnResponse(store, next.turn, next.assistantId, pendingResponse, true), 'awaiting_tool');
    assert.deepEqual(saved().parts, [completed, pendingCall]);
    // Repeated finish delivery must neither duplicate the new call nor regress prior output.
    persistTurnResponse(store, next.turn, next.assistantId, pendingResponse, true);
    assert.deepEqual(saved().parts, [completed, pendingCall]);
    store.setTurnState(conversation.id, next.turn.id, 'failed');
    const recovered = saved().parts[1];
    assert.ok('state' in recovered && recovered.state === 'output-error');
    assert.deepEqual(saved().parts[0], completed);
    assert.deepEqual(getBuildParametricModelOutput(saved().parts), artifact);
  }
});
test('instant browser answer waits for the full advertised server step before completing', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  const answer = { type: 'tool-answer_user' as const, toolCallId: 'answer', state: 'output-available' as const, input: { message: 'Hello.' }, output: { message: 'Hello.' } };
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [answer] });
  assert.equal(store.getTurn(conversation.id, reserved.turn.id).state, 'running');
  assert.equal(persistTurnResponse(store, reserved.turn, reserved.assistantId,
    response(reserved.assistantId, [{ ...answer, state: 'input-available', output: undefined }]), false), 'completed');
  assert.equal(store.getTurn(conversation.id, reserved.turn.id).state, 'completed');
  assert.deepEqual(saved().parts, [answer]);
});
test('Stop rejects delayed server completion without disturbing a later user request', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  store.cancelTurn(conversation.id, reserved.turn.id);
  const original = saved();
  assert.equal(persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, [build('late', true)]), false), 'stale');
  assert.deepEqual(saved(), original);
});
test('ceiling failure is durable and retains the last completed artifact', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [build('done', true)] });
  persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, [build('done')]), false);
  for (let step = 1; step < MAX_TURN_STEPS; step++) {
    reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id);
    store.setTurnState(conversation.id, reserved.turn.id, 'awaiting_tool');
  }
  assert.throws(() => reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id), /60-step CAD turn limit/);
  assert.equal(store.getTurn(conversation.id, reserved.turn.id).state, 'failed');
  assert.deepEqual(getBuildParametricModelOutput(saved().parts), artifact);
});
test('catalog accepts exact IDs only, never remaps missing models or accepts an empty catalog', () => {
  assert.equal(selectCatalogModel('provider/model/exact', [{ id: 'provider/model/exact' }]), 'provider/model/exact');
  assert.throws(() => selectCatalogModel('model/exact', [{ id: 'provider/model/exact' }]), /unavailable/);
  assert.throws(() => selectCatalogModel('provider/model/exact', []), /No chat model/);
});
test('model failures cannot echo upstream response bodies or credentials', () => {
  const error = Object.assign(new Error('Bearer secret / raw body'), { statusCode: 401, responseBody: 'secret' });
  assert.match(safeModelError(error), /refused/);
  assert.doesNotMatch(safeModelError(error), /Bearer|secret|raw body/);
  assert.match(safeModelError({ statusCode: 429 }), /rate limited/);
});

test('answer before build cannot complete early and partial browser saves retain all advertised calls', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  const answer = { type: 'tool-answer_user' as const, toolCallId: 'answer-first', state: 'output-available' as const, input: { message: 'Building.' }, output: { message: 'Building.' } };
  const pendingAnswer = { ...answer, state: 'input-available' as const, output: undefined };
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [answer] });
  assert.equal(store.getTurn(conversation.id, reserved.turn.id).state, 'running');
  assert.throws(() => reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id), /not awaiting/);
  assert.equal(persistTurnResponse(store, reserved.turn, reserved.assistantId,
    response(reserved.assistantId, [pendingAnswer, build('later-build')]), false), 'awaiting_tool');
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [answer] });
  assert.equal(saved().parts.length, 2);
  assert.equal(store.getTurn(conversation.id, reserved.turn.id).state, 'awaiting_tool');
  assert.throws(() => reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id), /not all been saved/);
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [answer, build('later-build', true)] });
  assert.equal(store.getTurn(conversation.id, reserved.turn.id).state, 'completed');
  assert.deepEqual(saved().parts, [answer, build('later-build', true)]);
});
test('partial current-round browser PATCH cannot drop advertised tools or regress prior resolved inputs', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  const completed = build('one', true);
  store.patchMessage(conversation.id, reserved.assistantId, { turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [completed] });
  persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, [build('one')]), false);
  const next = reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id);
  persistTurnResponse(store, next.turn, next.assistantId, response(next.assistantId, [completed, build('two')]), true);
  store.patchMessage(conversation.id, next.assistantId, { turnId: next.turn.id, turnStep: next.turn.steps,
    parts: [{ ...build('one'), input: { ...artifact, code: 'stale code' } }] });
  assert.deepEqual(saved().parts, [completed, build('two')]);
  assert.throws(() => reserveTurn(store, conversation.id, next.assistantId, 'ignored', next.turn.id), /not all been saved/);
});
test('old-round browser snapshots cannot replace the current explanation or metadata', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  const oldParts: AppUIMessage['parts'] = [{ type: 'text', text: 'First explanation' }, build('one', true)];
  store.patchMessage(conversation.id, reserved.assistantId, {
    turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: oldParts,
  });
  persistTurnResponse(store, reserved.turn, reserved.assistantId,
    response(reserved.assistantId, [oldParts[0]!, build('one')]), false);
  const next = reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id);
  const currentParts: AppUIMessage['parts'] = [{ type: 'text', text: 'New explanation' }, build('one', true), build('two')];
  store.patchMessage(conversation.id, next.assistantId, {
    turnId: next.turn.id, turnStep: next.turn.steps, parts: currentParts,
  }, { modelResponse: true });
  const current = saved();
  for (const turnStep of [reserved.turn.steps, next.turn.steps + 1]) {
    assert.throws(() => store.patchMessage(conversation.id, next.assistantId, {
      turnId: next.turn.id, turnStep, parts: oldParts, metadata: { model: 'stale/model' },
    }), /Stale turn step/);
    assert.deepEqual(saved(), current);
  }
  for (const invalid of [
    { turnId: next.turn.id }, { turnStep: next.turn.steps },
    { turnId: next.turn.id, turnStep: 0 }, { turnId: next.turn.id, turnStep: 1.5 },
  ]) {
    assert.throws(() => store.patchMessage(conversation.id, next.assistantId, {
      ...invalid, parts: oldParts,
    }), /Malformed request/);
    assert.deepEqual(saved(), current);
  }
});

test('partial same-round browser output cannot replace final server prose or ordering', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  const finalParts: AppUIMessage['parts'] = [
    { type: 'text', text: 'Final server explanation.', state: 'done' },
    build('one'),
    { type: 'text', text: 'Additional explanation after the tool.', state: 'done' },
  ];
  persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, finalParts), false);
  store.patchMessage(conversation.id, reserved.assistantId, {
    turnId: reserved.turn.id, turnStep: reserved.turn.steps,
    parts: [{ type: 'text', text: 'Older partial explanation.' }, build('one', true)],
  });
  assert.deepEqual(saved().parts, [finalParts[0], build('one', true), finalParts[2]]);
});

test('pending-tool continuation retains newly streamed prose, reasoning and step order', (t) => {
  const { store, conversation, reserved, saved } = workspace(t);
  store.patchMessage(conversation.id, reserved.assistantId, {
    turnId: reserved.turn.id, turnStep: reserved.turn.steps, parts: [build('one', true)],
  });
  persistTurnResponse(store, reserved.turn, reserved.assistantId, response(reserved.assistantId, [build('one')]), false);
  const next = reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id);
  const answer = { type: 'tool-answer_user' as const, toolCallId: 'answer', state: 'input-available' as const,
    input: { message: 'The plate is complete.' } };
  const prose: AppUIMessage['parts'] = [
    { type: 'step-start' },
    { type: 'reasoning', text: 'Compiler feedback confirms the dimensions.', state: 'done' },
    { type: 'text', text: 'Final dimensional explanation.', state: 'done' },
  ];
  persistTurnResponse(store, next.turn, next.assistantId,
    response(next.assistantId, [build('one'), ...prose, answer]), true);
  const completedAnswer = { ...answer, state: 'output-available' as const, output: answer.input };
  store.patchMessage(conversation.id, next.assistantId, {
    turnId: next.turn.id, turnStep: next.turn.steps, parts: [build('one'), completedAnswer],
  });
  assert.deepEqual(saved().parts, [build('one', true), ...prose, completedAnswer]);
});
