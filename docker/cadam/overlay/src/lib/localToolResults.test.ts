import assert from 'node:assert/strict';
import { test } from 'node:test';
import { LocalToolResults, persistToolResult } from './localToolResults.ts';

test('save failure pauses before SDK output, and retry saves the same completed result first', async () => {
  const queue = new LocalToolResults();
  const abort = new AbortController();
  const calls: string[] = [];
  let fail = true;
  const persist = async () => {
    calls.push('persist');
    if (fail) throw new Error('Storage unavailable');
  };
  await queue.submit('project', 'tool-call', {
    signal: abort.signal,
    run: () => persistToolResult(abort.signal, persist, () => { calls.push('sdk-output'); }),
  });
  assert.deepEqual(calls, ['persist']);
  assert.equal(queue.error('project'), 'Storage unavailable');
  assert.equal(queue.pending('project'), true);
  fail = false;
  await queue.retry('project');
  assert.deepEqual(calls, ['persist', 'persist', 'sdk-output']);
  assert.equal(queue.error('project'), null);
  assert.equal(queue.pending('project'), false);
});

test('a paused tool cannot be bypassed by a later tool from the same stream', async () => {
  const queue = new LocalToolResults();
  const abort = new AbortController();
  const calls: string[] = [];
  let fail = true;
  await queue.submit('project', 'build', {
    signal: abort.signal,
    run: async () => { if (fail) throw new Error('save failed'); calls.push('build saved'); },
  });
  await queue.submit('project', 'answer', {
    signal: abort.signal, run: async () => { calls.push('answer saved'); },
  });
  assert.deepEqual(calls, []);
  fail = false;
  await queue.retry('project');
  assert.deepEqual(calls, ['build saved', 'answer saved']);
});

test('Stop during compile prevents every later persistence and SDK result', async () => {
  const queue = new LocalToolResults();
  const abort = new AbortController();
  const calls: string[] = [];
  await queue.submit('project', 'build', {
    signal: abort.signal,
    run: async () => {
      // The compiler may still finish in the singleton worker after Stop.
      abort.abort();
      await persistToolResult(abort.signal,
        async () => { calls.push('persist'); }, () => { calls.push('sdk-output'); });
    },
  });
  assert.deepEqual(calls, []);
  assert.equal(queue.error('project'), null);
  assert.equal(queue.pending('project'), false);
});

test('Stop racing a committed save does not apply a late SDK tool output', async () => {
  const abort = new AbortController();
  const calls: string[] = [];
  await assert.rejects(persistToolResult(abort.signal, async () => {
    calls.push('persist');
    abort.abort();
  }, () => { calls.push('sdk-output'); }), { name: 'AbortError' });
  assert.deepEqual(calls, ['persist']);
});

test('cancelled paused saves are discarded, not retried into a new turn', async () => {
  const queue = new LocalToolResults();
  const abort = new AbortController();
  let saves = 0;
  await queue.submit('project', 'build', {
    signal: abort.signal, run: async () => { saves++; throw new Error('save failed'); },
  });
  abort.abort();
  await queue.retry('project');
  assert.equal(saves, 1);
  assert.equal(queue.pending('project'), false);
  assert.equal(queue.error('project'), null);
});

test('paused results and their error survive subscribers navigating away and back', async () => {
  const queue = new LocalToolResults();
  const abort = new AbortController();
  const unsubscribe = queue.subscribe(() => {});
  unsubscribe();
  await queue.submit('project', 'build', {
    signal: abort.signal, run: async () => { throw new Error('Disk full'); },
  });
  assert.equal(queue.error('project'), 'Disk full');
  assert.equal(queue.pending('project'), true);
  queue.clear('project');
  assert.equal(queue.error('project'), null);
  assert.equal(queue.pending('project'), false);
});
