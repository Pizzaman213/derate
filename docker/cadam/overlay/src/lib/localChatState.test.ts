import assert from 'node:assert/strict';
import { test } from 'node:test';
import { LocalChatState } from './localChatState.ts';
import type { AppUIMessage } from '../../shared/chatAi.ts';

const queuedMessage: AppUIMessage = { id: 'user-message', role: 'user', parts: [{ type: 'text', text: 'Build a plate' }] };

test('initial and continuation snapshots keep exact server steps and the initial model selection', () => {
  const state = new LocalChatState();
  const model = 'provider/organization/model-name:quant';
  let selectedModel = model;
  state.begin('project', selectedModel);
  assert.equal(state.active('project'), null);
  assert.deepEqual(state.request('project'), { conversationId: 'project', model });
  assert.equal(state.receive('project', { conversationId: 'project', turnId: 'turn-1', model, step: 1 }), true);
  const initial = state.active('project');
  assert.deepEqual(initial, { turnId: 'turn-1', model, step: 1 });
  selectedModel = 'another/exact-served-ID';
  assert.deepEqual(state.request('project'), { conversationId: 'project', turnId: 'turn-1' });
  assert.equal(state.receive('project', { conversationId: 'project', turnId: 'turn-1', model, step: 2 }), true);
  assert.deepEqual(state.active('project'), { turnId: 'turn-1', model, step: 2 });
  assert.deepEqual(initial, { turnId: 'turn-1', model, step: 1 });
  assert.deepEqual(state.request('project'), { conversationId: 'project', turnId: 'turn-1' });
  state.begin('project', selectedModel);
  assert.equal(state.active('project'), null);
  assert.deepEqual(state.request('project'), { conversationId: 'project', model: selectedModel });
});

test('a delayed response cannot replace the model snapshot or a newer turn', () => {
  const state = new LocalChatState();
  state.begin('project', 'model-a');
  const epoch = state.epoch('project');
  assert.equal(state.receive('project', { conversationId: 'other', turnId: 'turn-a', model: 'model-a', step: 1 }), false);
  assert.equal(state.receive('project', { conversationId: 'project', turnId: 'turn-a', model: 'model-b', step: 1 }), false);
  state.begin('project', 'model-a');
  assert.equal(state.receive('project', { conversationId: 'project', turnId: 'old-turn', model: 'model-a', step: 9 }, epoch), false);
  assert.equal(state.receive('project', { conversationId: 'project', turnId: 'current-turn', model: 'model-a', step: 1 }), true);
  assert.equal(state.receive('project', { conversationId: 'project', turnId: 'different-turn', model: 'model-a', step: 2 }), false);
  assert.deepEqual(state.active('project'), { turnId: 'current-turn', model: 'model-a', step: 1 });
});

test('Stop before data-turn rejects late reservation and queued initial inference', () => {
  const state = new LocalChatState();
  state.begin('project', 'model');
  state.queue('project', queuedMessage);
  assert.equal(state.cancel('project'), null);
  assert.equal(state.receive('project', { conversationId: 'project', turnId: 'late-turn', model: 'model', step: 1 }), false);
  assert.equal(state.active('project'), null);
  assert.equal(state.takeQueued('project', true), null);
  assert.throws(() => state.request('project'), /stopped/);
});

test('Stop aborts tool work synchronously, while a new turn gets an independent signal', () => {
  const state = new LocalChatState();
  state.begin('project', 'model');
  state.receive('project', { conversationId: 'project', turnId: 'turn', model: 'model', step: 3 });
  const signal = state.signal('project', 'turn', 3);
  assert.equal(signal.aborted, false);
  assert.deepEqual(state.cancel('project'), { turnId: 'turn', model: 'model', step: 3 });
  assert.equal(signal.aborted, true);
  assert.throws(() => state.signal('project', 'turn', 3), /stale/);
  state.begin('project', 'next-model');
  state.receive('project', { conversationId: 'project', turnId: 'next-turn', model: 'next-model', step: 1 });
  assert.equal(state.signal('project', 'next-turn', 1).aborted, false);
});

test('first message waits for editor tool callbacks and is consumed only once', () => {
  const state = new LocalChatState();
  state.queue('project', queuedMessage);
  state.queue('project', queuedMessage);
  assert.equal(state.takeQueued('project', false), null);
  assert.equal(state.takeQueued('project', true), queuedMessage);
  assert.equal(state.takeQueued('project', true), null);
});

test('starting another turn invalidates in-flight compiler/upload guards', () => {
  const state = new LocalChatState();
  state.begin('project', 'model');
  state.receive('project', { conversationId: 'project', turnId: 'turn', model: 'model', step: 1 });
  const signal = state.signal('project', 'turn', 1);
  const epoch = state.epoch('project');
  state.begin('project', 'next-model');
  assert.equal(signal.aborted, true);
  assert.equal(state.isCurrent('project', epoch), false);
  assert.throws(() => state.signal('project', 'turn', 1), /stale/);
});

test('cache eviction cannot reuse an old request epoch', () => {
  const state = new LocalChatState();
  state.begin('project', 'same-model');
  const epoch = state.epoch('project');
  state.forget('project');
  state.begin('project', 'same-model');
  assert.equal(state.receive('project', {
    conversationId: 'project', turnId: 'evicted-old-turn', model: 'same-model', step: 1,
  }, epoch), false);
  assert.equal(state.active('project'), null);
});

test('missing or invalid steps never create a usable active turn or change its snapshot', () => {
  const state = new LocalChatState();
  state.begin('project', 'model');
  const update = { conversationId: 'project', turnId: 'turn', model: 'model' };
  for (const step of [undefined, null, 0, -1, 1.5, '1', NaN, Infinity, Number.MAX_SAFE_INTEGER + 1]) {
    assert.equal(state.receive('project', { ...update, step }), false);
    assert.equal(state.active('project'), null);
    assert.throws(() => state.signal('project', 'turn', 1), /stale/);
  }
  assert.equal(state.receive('project', { ...update, step: 7 }), true);
  for (const step of [undefined, 0, 6, '8']) {
    assert.equal(state.receive('project', { ...update, step }), false);
    assert.deepEqual(state.active('project'), { turnId: 'turn', model: 'model', step: 7 });
  }
});

test('same-turn advancement suppresses old-round chunks and aborts only older tool jobs', () => {
  const state = new LocalChatState();
  state.begin('project', 'model');
  const epoch = state.epoch('project');
  const update = { conversationId: 'project', turnId: 'turn', model: 'model' };
  state.receive('project', { ...update, step: 1 }, epoch);
  const firstSignal = state.signal('project', 'turn', 1);
  assert.equal(state.isCurrent('project', epoch, 1), true);
  assert.equal(state.receive('project', { ...update, step: 2 }, epoch), true);
  const nextSignal = state.signal('project', 'turn', 2);
  assert.equal(firstSignal.aborted, true);
  assert.equal(nextSignal.aborted, false);
  assert.equal(state.isCurrent('project', epoch, 1), false);
  assert.equal(state.isCurrent('project', epoch, 2), true);
  assert.throws(() => state.signal('project', 'turn', 1), /stale/);
  assert.equal(state.receive('project', { ...update, step: 1 }, epoch), false);
  assert.equal(state.isCurrent('project', epoch), true);
  assert.equal(nextSignal.aborted, false);
  assert.equal(state.receive('project', { ...update, step: 2 }, epoch), true);
  assert.equal(state.signal('project', 'turn', 2), nextSignal);
  state.cancel('project');
  assert.equal(nextSignal.aborted, true);
  assert.equal(state.receive('project', { ...update, step: 3 }, epoch), false);
  assert.equal(state.isCurrent('project', epoch, 2), false);
});
