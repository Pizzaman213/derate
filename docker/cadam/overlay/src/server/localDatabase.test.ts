import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { TestContext } from 'node:test';
import { mkdtempSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { randomUUID } from 'node:crypto';
import { LocalDatabase } from './localDatabase.ts';
import { LocalStore } from './localStore.ts';

function workspace(t: TestContext) {
  const directory = mkdtempSync(join(tmpdir(), 'cadam-transactions-'));
  const database = new LocalDatabase(directory);
  const store = new LocalStore(database);
  t.after(() => { database.close(); rmSync(directory, { recursive: true, force: true }); });
  return { database, store };
}
test('repository calls compose inside one atomic reservation/finish transaction', (t) => {
  const { database, store } = workspace(t);
  const project = store.createConversation({ id: randomUUID(), title: 'Plate' });
  const turnId = randomUUID();
  const assistantId = randomUUID();
  database.transaction(() => {
    const turn = store.startTurn(project.id, { id: turnId, model: 'exact/model', parent_message_id: null });
    store.insertMessage(project.id, { id: assistantId, role: 'assistant', parent_message_id: null, parts: [] }, { turnId, turnStep: turn.steps });
    store.patchMessage(project.id, assistantId, { metadata: { originalCode: 'width=40;' }, turnId, turnStep: turn.steps });
    store.setTurnState(project.id, turnId, 'awaiting_tool');
  });
  assert.equal(store.getTurn(project.id, turnId).state, 'awaiting_tool');
  assert.equal(store.getConversation(project.id).current_message_leaf_id, assistantId);
  assert.equal(store.listMessages(project.id)[0]!.metadata?.originalCode, 'width=40;');
});
test('outer rollback undoes successful nested repository operations', (t) => {
  const { database, store } = workspace(t);
  const id = randomUUID();
  assert.throws(() => database.transaction(() => {
    store.createConversation({ id, title: 'Must roll back' });
    database.transaction(() => store.patchConversation(id, { title: 'Nested update' }));
    throw new Error('outer failure');
  }), /outer failure/);
  assert.equal(store.listConversations().length, 0);
  assert.equal(store.createConversation({ id, title: 'After rollback' }).title, 'After rollback');
});
test('a caught child rollback leaves the parent transaction usable without leaking child writes', (t) => {
  const { database, store } = workspace(t);
  const first = randomUUID();
  const discarded = randomUUID();
  const last = randomUUID();
  database.transaction(() => {
    store.createConversation({ id: first, title: 'Keep first' });
    assert.throws(() => database.transaction(() => {
      store.createConversation({ id: discarded, title: 'Discard child' });
      throw new Error('child failure');
    }), /child failure/);
    store.createConversation({ id: last, title: 'Keep last' });
  });
  assert.deepEqual(new Set(store.listConversations().map((project) => project.id)), new Set([first, last]));
});
test('deferred commit failure rolls back the outer transaction and resets nesting for the next write', (t) => {
  const { database, store } = workspace(t);
  const id = randomUUID();
  assert.throws(() => database.transaction(() => {
    store.createConversation({ id, title: 'Invalid leaf' });
    database.db.prepare('UPDATE conversations SET current_message_leaf_id = ? WHERE id = ?').run(randomUUID(), id);
  }));
  assert.equal(store.listConversations().length, 0);
  assert.equal(store.createConversation({ id, title: 'Valid retry' }).title, 'Valid retry');
});
