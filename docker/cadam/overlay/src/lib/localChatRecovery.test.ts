import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { AppUIMessage } from '../../shared/chatAi.ts';
import { recoverSavedChat } from './localChatRecovery.ts';
import { LocalChatState } from './localChatState.ts';

function loadedChat(resolved = false) {
  return {
    status: 'ready',
    messages: [{
      id: 'assistant', role: 'assistant', metadata: { turnId: 'saved-turn', model: 'saved/model' },
      parts: [{
        type: 'tool-build_parametric_model', toolCallId: 'build',
        state: resolved ? 'output-available' : 'input-available',
        input: { title: 'Plate', version: 'v1', code: 'cube([40, 30, 4]); // plate' },
        ...(resolved ? { output: { status: 'success', message: 'Compiled' } } : {}),
      }],
    }] as AppUIMessage[],
  };
}

function toolState(chat: { messages: AppUIMessage[] }) {
  const part = chat.messages[0].parts[0];
  return 'state' in part ? part.state : undefined;
}

test('fresh browser recovery cancels the saved turn before UI repair and new inference', async () => {
  const chat = loadedChat();
  const state = new LocalChatState();
  const cancellation = Promise.withResolvers<void>();
  const calls: string[] = [];
  const cancel = async (conversationId: string, turnId: string) => {
    calls.push(`${conversationId}:${turnId}`);
    await cancellation.promise;
    calls.push('cancelled');
  };
  const recovery = recoverSavedChat('project', chat, false, cancel);
  const send = recovery.then(() => {
    state.begin('project', 'new/model');
    calls.push('inference');
  });
  assert.equal(recoverSavedChat('project', chat, false, cancel), recovery);
  assert.deepEqual(calls, ['project:saved-turn']);
  assert.equal(toolState(chat), 'input-available');
  assert.throws(() => state.request('project'), /Begin a new chat turn/);
  cancellation.resolve();
  await send;
  assert.deepEqual(calls, ['project:saved-turn', 'cancelled', 'inference']);
  assert.equal(toolState(chat), 'output-error');
  assert.deepEqual(state.request('project'), { conversationId: 'project', model: 'new/model' });
});

test('resolved builds still reconcile interrupted continuations without changing saved results', async () => {
  const chat = loadedChat(true);
  const original = structuredClone(chat.messages);
  const cancelled: string[] = [];
  await recoverSavedChat('project', chat, false, async (_id, turnId) => { cancelled.push(turnId); });
  assert.deepEqual(cancelled, ['saved-turn']);
  assert.deepEqual(chat.messages, original);
  // Reopening a completed/recovered cached chat must not keep cancelling it.
  await recoverSavedChat('project', chat, false, async () => { assert.fail('already reconciled'); });
});

test('navigation preserves a live cached compiler even when the SDK is ready', async () => {
  const chat = loadedChat();
  const original = structuredClone(chat.messages);
  await recoverSavedChat('project', chat, true, async () => { assert.fail('live worker was cancelled'); });
  assert.deepEqual(chat.messages, original);
  // Later idle navigation reuses the same Chat, not a fresh browser snapshot.
  await recoverSavedChat('project', chat, false, async () => { assert.fail('cached chat was cancelled'); });
  assert.deepEqual(chat.messages, original);
});

test('navigation before data-turn preserves submitted/streaming cached requests', async () => {
  for (const status of ['submitted', 'streaming']) {
    const chat = { ...loadedChat(), status };
    const original = structuredClone(chat.messages);
    await recoverSavedChat('project', chat, false, async () => { assert.fail('live request was cancelled'); });
    assert.deepEqual(chat.messages, original);
  }
});

test('failed reconciliation rejects actions, leaves UI tools untouched, and can be retried', async () => {
  const chat = loadedChat();
  const original = structuredClone(chat.messages);
  let inference = false;
  let attempts = 0;
  const cancel = async () => {
    if (++attempts === 1) throw new Error('Cancellation service unavailable');
  };
  const send = () => recoverSavedChat('project', chat, false, cancel).then(() => { inference = true; });
  await assert.rejects(send(), /Cancellation service unavailable/);
  assert.equal(inference, false);
  assert.deepEqual(chat.messages, original);
  await send();
  assert.equal(attempts, 2);
  assert.equal(inference, true);
  assert.equal(toolState(chat), 'output-error');
});

test('recovery targets the latest assistant turn even with a saved user leaf', async () => {
  const chat = loadedChat(true);
  chat.messages.unshift({ id: 'older', role: 'assistant', parts: [], metadata: { turnId: 'older-turn' } });
  chat.messages.push({ id: 'user', role: 'user', parts: [{ type: 'text', text: 'Try again' }] });
  const calls: string[] = [];
  await recoverSavedChat('project', chat, false, async (_id, turnId) => { calls.push(turnId); });
  assert.deepEqual(calls, ['saved-turn']);
});
