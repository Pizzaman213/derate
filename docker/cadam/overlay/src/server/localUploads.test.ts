import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { TestContext } from 'node:test';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync, existsSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { crc32, deflateSync } from 'node:zlib';
import { LocalDatabase } from './localDatabase.ts';
import { LocalStore, LocalStoreError } from './localStore.ts';
import { LocalUploads } from './localUploads.ts';

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC', 'base64');
const stl = Buffer.from('solid plate\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid plate\n');
function referencePng(): Buffer {
  const chunk = (name: string, payload: Buffer) => {
    const data = Buffer.concat([Buffer.from(name), payload]);
    const length = Buffer.alloc(4); length.writeUInt32BE(payload.length);
    const checksum = Buffer.alloc(4); checksum.writeUInt32BE(crc32(data));
    return Buffer.concat([length, data, checksum]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(256, 0); header.writeUInt32BE(256, 4); header[8] = 8;
  return Buffer.concat([png.subarray(0, 8), chunk('IHDR', header),
    chunk('IDAT', deflateSync(Buffer.alloc(257 * 256))), chunk('IEND', Buffer.alloc(0))]);
}
function workspace(t: TestContext) {
  const directory = mkdtempSync(join(tmpdir(), 'cadam-uploads-'));
  const database = new LocalDatabase(directory);
  const store = new LocalStore(database);
  const uploads = new LocalUploads(store, false);
  const project = store.createConversation({ id: randomUUID(), title: 'Plate' });
  t.after(() => { database.close(); rmSync(directory, { recursive: true, force: true }); });
  return { directory, database, store, uploads, project };
}
function status(expected: number) {
  return (error: unknown) => error instanceof LocalStoreError && error.status === expected;
}
function assistantFixture(store: LocalStore, conversationId: string) {
  const turn = store.startTurn(conversationId, { id: randomUUID(), model: 'exact/model', parent_message_id: null });
  const assistant = store.insertMessage(conversationId, {
    id: randomUUID(), role: 'assistant', parent_message_id: null, parts: [], metadata: { turnId: turn.id },
  }, { turnId: turn.id, turnStep: turn.steps });
  return { turn, assistant };
}
test('local STL bytes and opaque owned image routes retain actual MIME and display names', (t) => {
  const { uploads, project, store } = workspace(t);
  const id = randomUUID();
  const metadata = uploads.put(project.id, 'mesh', id, stl, { mimeType: 'application/octet-stream', filename: '../display only.stl' });
  assert.equal(metadata.mime_type, 'model/stl');
  assert.equal(metadata.size, stl.length);
  assert.equal(metadata.original_name, '../display only.stl');
  assert.deepEqual(uploads.get(project.id, 'mesh', id).bytes, stl);
  assert.ok(!('storage_key' in metadata));
  const other = store.createConversation({ id: randomUUID(), title: 'Other' });
  assert.throws(() => uploads.get(other.id, 'mesh', id), status(404));
  const { turn, assistant } = assistantFixture(store, project.id);
  const image = assistant.id;
  uploads.put(project.id, 'thumbnail', image, png, { mimeType: 'image/png', filename: 'plate.png', turnId: turn.id, turnStep: turn.steps });
  assert.deepEqual(uploads.get(project.id, 'thumbnail', image).bytes, png);
  uploads.remove(project.id, 'thumbnail', image);
  assert.throws(() => uploads.get(project.id, 'thumbnail', image), status(404));
});
test('vision-off references, MIME spoofing, malformed STL and undersized vision references are rejected without rows', (t) => {
  const { uploads, store, project } = workspace(t);
  assert.throws(() => uploads.put(project.id, 'reference', randomUUID(), png, { mimeType: 'image/png', filename: 'ref.png' }), status(400));
  const visionUploads = new LocalUploads(store, true);
  assert.throws(() => visionUploads.put(project.id, 'reference', randomUUID(), png, { mimeType: 'image/png', filename: 'ref.png' }), status(400));
  assert.throws(() => uploads.put(project.id, 'thumbnail', randomUUID(), png, { mimeType: 'image/jpeg', filename: 'wrong.jpg' }), status(400));
  assert.throws(() => uploads.put(project.id, 'mesh', randomUUID(), Buffer.from('solid not an STL'), { mimeType: 'model/stl', filename: 'bad.stl' }), status(400));
  assert.throws(() => uploads.put(project.id, 'thumbnail', randomUUID(), Buffer.alloc(0), { mimeType: 'image/png', filename: 'empty.png' }), status(400));
  assert.equal(store.db.prepare('SELECT COUNT(*) AS count FROM uploads').get()!.count, 0);
});
test('complete JPEG and WebP reference containers remain supported', (t) => {
  const { store, project } = workspace(t);
  const uploads = new LocalUploads(store, true);
  const jpeg = Buffer.from('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAEAAQABAREA/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAA/AJ/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAf//Z', 'base64');
  const webp = Buffer.from('UklGRqoAAABXRUJQVlA4IJ4AAADwEACdASoAAQABPm02mUmkIyKhICgAgA2JaW7hdrEbQAnsA99snIe+2TkPfbJyHvtk5D32ych77ZOQ99snIe+2TkPfbJyHvtk5D32ych77ZOQ99snIe+2TkPfbJyHvtk5D32ych77ZOQ99snIe+2TkPfbJyHvtk5D32ych77ZOQ99snIe+2TkPfbJyHvtk4UAA/v/RoAAAAAAAAAAAAA==', 'base64');
  for (const [bytes, mime] of [[jpeg, 'image/jpeg'], [webp, 'image/webp']] as const) {
    const id = randomUUID();
    assert.equal(uploads.put(project.id, 'reference', id, bytes, { mimeType: mime, filename: 'reference' }).mime_type, mime);
    assert.deepEqual(uploads.get(project.id, 'reference', id).bytes, bytes);
    assert.throws(() => uploads.put(project.id, 'reference', randomUUID(), bytes.subarray(0, bytes.length - 2), { mimeType: mime, filename: 'truncated' }), status(400));
  }
});
test('header-only and malformed image data never create files or metadata', (t) => {
  const { uploads, store, project, directory } = workspace(t);
  const { turn, assistant } = assistantFixture(store, project.id);
  const corruptCrc = Buffer.from(png); corruptCrc[29] = corruptCrc[29]! ^ 1;
  const corruptZlib = Buffer.from(png); corruptZlib[44] = corruptZlib[44]! ^ 1;
  corruptZlib.writeUInt32BE(crc32(corruptZlib.subarray(37, 53)), 53);
  const huge = Buffer.from(png); huge.writeUInt32BE(0x7fffffff, 16);
  huge.writeUInt32BE(crc32(huge.subarray(12, 29)), 29);
  const filtered = deflateSync(Buffer.from([5, 0, 0, 0]));
  const length = Buffer.alloc(4); length.writeUInt32BE(filtered.length);
  const body = Buffer.concat([Buffer.from('IDAT'), filtered]);
  const checksum = Buffer.alloc(4); checksum.writeUInt32BE(crc32(body));
  const badFilterPng = Buffer.concat([png.subarray(0, 33), length, body, checksum, png.subarray(-12)]);
  const jpegHeader = Buffer.from([255, 216, 255, 192, 0, 11, 8, 1, 0, 1, 0, 1, 1, 17, 0, 255, 217]);
  const webpHeader = Buffer.alloc(30);
  webpHeader.write('RIFF'); webpHeader.writeUInt32LE(22, 4); webpHeader.write('WEBPVP8X', 8); webpHeader.writeUInt32LE(10, 16);
  for (const [bytes, mime] of [
    [png.subarray(0, 33), 'image/png'], [png.subarray(0, -12), 'image/png'],
    [corruptCrc, 'image/png'], [corruptZlib, 'image/png'], [huge, 'image/png'],
    [badFilterPng, 'image/png'], [jpegHeader, 'image/jpeg'], [webpHeader, 'image/webp'],
  ] as const) {
    assert.throws(() => uploads.put(project.id, 'thumbnail', assistant.id, bytes, { mimeType: mime, filename: 'invalid', turnId: turn.id, turnStep: turn.steps }), status(400));
  }
  assert.equal(store.db.prepare('SELECT COUNT(*) AS count FROM uploads').get()!.count, 0);
  assert.equal(existsSync(join(directory, 'uploads')), false);
});
test('vision-enabled references accept actual image bytes at the minimum dimensions', (t) => {
  const { store, project } = workspace(t);
  const uploads = new LocalUploads(store, true);
  const bytes = referencePng();
  const id = randomUUID();
  assert.equal(uploads.put(project.id, 'reference', id, bytes, { mimeType: 'image/png', filename: 'reference.png' }).mime_type, 'image/png');
  assert.deepEqual(uploads.get(project.id, 'reference', id).bytes, bytes);
});
test('failed file write cannot leave usable metadata; replacing bytes preserves an owned atomic object', (t) => {
  const { uploads, store, directory, project } = workspace(t);
  const root = join(directory, 'uploads');
  writeFileSync(root, 'not a directory');
  const id = randomUUID();
  assert.throws(() => uploads.put(project.id, 'mesh', id, stl, { mimeType: 'model/stl', filename: 'plate.stl' }));
  assert.throws(() => uploads.getMetadata(project.id, 'mesh', id), status(404));
  rmSync(root);
  const first = uploads.put(project.id, 'mesh', id, stl, { mimeType: 'model/stl', filename: 'plate.stl' });
  const changed = Buffer.from(stl.toString().replace('vertex 1 0 0', 'vertex 2 0 0'));
  const next = uploads.put(project.id, 'mesh', id, changed, { mimeType: 'model/stl', filename: 'changed.stl' });
  assert.equal(next.created_at, first.created_at);
  assert.deepEqual(uploads.get(project.id, 'mesh', id).bytes, changed);
  assert.equal(store.db.prepare('SELECT COUNT(*) AS count FROM uploads').get()!.count, 1);
  assert.equal(readdirSync(join(root, project.id)).length, 1);
});
test('database failure after an atomic file rename rolls back metadata and removes the uncommitted bytes', (t) => {
  const { uploads, store, directory, project } = workspace(t);
  store.db.exec("CREATE TRIGGER reject_upload BEFORE INSERT ON uploads BEGIN SELECT RAISE(ABORT, 'test write failure'); END");
  const id = randomUUID();
  assert.throws(() => uploads.put(project.id, 'mesh', id, stl, { mimeType: 'model/stl', filename: 'plate.stl' }));
  assert.throws(() => uploads.getMetadata(project.id, 'mesh', id), status(404));
  assert.equal(readdirSync(join(directory, 'uploads', project.id)).length, 0);
});
test('cancelled, failed and stale compile uploads cannot mutate thumbnails even when their turn header is omitted', (t) => {
  const { uploads, store, project } = workspace(t);
  const { turn, assistant } = assistantFixture(store, project.id);
  const id = assistant.id;
  assert.throws(() => uploads.put(project.id, 'thumbnail', id, png, { mimeType: 'image/png', filename: 'plate.png' }), status(409));
  uploads.put(project.id, 'thumbnail', id, png, { mimeType: 'image/png', filename: 'plate.png', turnId: turn.id, turnStep: turn.steps });
  store.cancelTurn(project.id, turn.id);
  assert.throws(() => uploads.put(project.id, 'inspection', randomUUID(), png, { mimeType: 'image/png', filename: 'sheet.png', turnId: turn.id, turnStep: turn.steps }), status(409));
  assert.throws(() => uploads.put(project.id, 'thumbnail', id, png, { mimeType: 'image/png', filename: 'late.png' }), status(409));
  const next = store.startTurn(project.id, { id: randomUUID(), model: 'other/model', parent_message_id: null });
  assert.throws(() => uploads.put(project.id, 'thumbnail', id, png, { mimeType: 'image/png', filename: 'late.png', turnId: turn.id, turnStep: turn.steps }), status(409));
  assert.throws(() => uploads.put(project.id, 'thumbnail', id, png, { mimeType: 'image/png', filename: 'cross-turn.png', turnId: next.id, turnStep: next.steps }), status(409));
  assert.throws(() => uploads.put(project.id, 'inspection', randomUUID(), png, { mimeType: 'image/png', filename: 'arbitrary.png', turnId: next.id, turnStep: next.steps }), status(409));
  const nextAssistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: null, parts: [] }, { turnId: next.id, turnStep: next.steps });
  uploads.put(project.id, 'inspection', nextAssistant.id, png, { mimeType: 'image/png', filename: 'current.png', turnId: next.id, turnStep: next.steps });
  store.setTurnState(project.id, next.id, 'failed');
  assert.throws(() => uploads.put(project.id, 'thumbnail', id, png, { mimeType: 'image/png', filename: 'late.png' }), status(409));
  assert.equal(uploads.getMetadata(project.id, 'thumbnail', id).original_name, 'plate.png');
  const final = assistantFixture(store, project.id);
  uploads.put(project.id, 'thumbnail', final.assistant.id, png, { mimeType: 'image/png', filename: 'final.png', turnId: final.turn.id, turnStep: final.turn.steps });
  store.setTurnState(project.id, final.turn.id, 'completed');
  assert.throws(() => uploads.put(project.id, 'thumbnail', id, png, { mimeType: 'image/png', filename: 'no-header.png' }), status(409));
  assert.throws(() => uploads.put(project.id, 'thumbnail', final.assistant.id, png, { mimeType: 'image/png', filename: 'completed.png', turnId: final.turn.id, turnStep: final.turn.steps }), status(409));
});
test('older, future and missing round uploads cannot replace current thumbnail or inspection bytes', (t) => {
  const { uploads, store, project, directory } = workspace(t);
  const { turn, assistant } = assistantFixture(store, project.id);
  for (const kind of ['thumbnail', 'inspection'] as const) {
    uploads.put(project.id, kind, assistant.id, png, {
      mimeType: 'image/png', filename: 'old.png', turnId: turn.id, turnStep: turn.steps,
    });
  }
  store.setTurnState(project.id, turn.id, 'awaiting_tool');
  const next = store.continueTurn(project.id, turn.id);
  const current = referencePng();
  for (const kind of ['thumbnail', 'inspection'] as const) {
    uploads.put(project.id, kind, assistant.id, current, {
      mimeType: 'image/png', filename: 'current.png', turnId: next.id, turnStep: next.steps,
    });
    for (const turnStep of [turn.steps, next.steps + 1, undefined]) {
      assert.throws(() => uploads.put(project.id, kind, assistant.id, png, {
        mimeType: 'image/png', filename: 'stale.png', turnId: next.id, turnStep,
      }), status(turnStep === undefined ? 400 : 409));
      assert.deepEqual(uploads.get(project.id, kind, assistant.id).bytes, current);
      assert.equal(uploads.getMetadata(project.id, kind, assistant.id).original_name, 'current.png');
    }
  }
  assert.equal(readdirSync(join(directory, 'uploads', project.id)).length, 2);
});
test('deletion aborts inference, removes owned bytes and prevents late writes from resurrecting work', (t) => {
  const { uploads, store, directory, project } = workspace(t);
  const id = randomUUID();
  uploads.put(project.id, 'mesh', id, stl, { mimeType: 'model/stl', filename: 'plate.stl' });
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'exact/model', parent_message_id: null });
  const controller = new AbortController();
  store.registerTurnAbort(project.id, turn.id, controller);
  uploads.deleteConversation(project.id);
  assert.equal(controller.signal.aborted, true);
  assert.equal(store.listConversations().length, 0);
  assert.equal(existsSync(join(directory, 'uploads', project.id)), false);
  assert.throws(() => uploads.get(project.id, 'mesh', id), status(404));
  assert.throws(() => uploads.put(project.id, 'thumbnail', randomUUID(), png, { mimeType: 'image/png', filename: 'late.png', turnId: turn.id, turnStep: turn.steps }), status(404));
  assert.throws(() => store.insertMessage(project.id, { id: randomUUID(), role: 'user', parent_message_id: null, parts: [] }), status(404));
});
test('failed final deletion keeps a durable invisible marker; startup cleanup can finish it', (t) => {
  const { uploads, store, project } = workspace(t);
  uploads.put(project.id, 'mesh', randomUUID(), stl, { mimeType: 'model/stl', filename: 'plate.stl' });
  store.db.exec("CREATE TRIGGER reject_project_delete BEFORE DELETE ON conversations BEGIN SELECT RAISE(ABORT, 'test deletion failure'); END");
  assert.throws(() => uploads.deleteConversation(project.id));
  assert.deepEqual(store.pendingDeletions(), [project.id]);
  assert.equal(store.listConversations().length, 0);
  assert.throws(() => store.getConversation(project.id), status(404));
  store.db.exec('DROP TRIGGER reject_project_delete');
  uploads.recoverDeletions();
  assert.deepEqual(store.pendingDeletions(), []);
  assert.equal(store.db.prepare('SELECT COUNT(*) AS count FROM conversations').get()!.count, 0);
});
test('upload deletion rolls back metadata without unlinking bytes when the database delete fails', (t) => {
  const { uploads, store, project } = workspace(t);
  const id = randomUUID();
  uploads.put(project.id, 'mesh', id, stl, { mimeType: 'model/stl', filename: 'plate.stl' });
  store.db.exec("CREATE TRIGGER reject_delete BEFORE DELETE ON uploads BEGIN SELECT RAISE(ABORT, 'test deletion failure'); END");
  assert.throws(() => uploads.remove(project.id, 'mesh', id));
  assert.deepEqual(uploads.get(project.id, 'mesh', id).bytes, stl);
  assert.equal(store.db.prepare('SELECT COUNT(*) AS count FROM upload_removals').get()!.count, 0);
});
test('failed upload-file cleanup leaves a durable removal record that startup can finish', (t) => {
  const { uploads, store, directory, project } = workspace(t);
  const id = randomUUID();
  uploads.put(project.id, 'mesh', id, stl, { mimeType: 'model/stl', filename: 'plate.stl' });
  const key = String(store.db.prepare('SELECT storage_key FROM uploads WHERE id = ?').get(id)!.storage_key);
  const filename = join(directory, 'uploads', project.id, key);
  rmSync(filename);
  mkdirSync(filename);
  writeFileSync(join(filename, 'blocked'), 'prevent file unlink');
  assert.throws(() => uploads.remove(project.id, 'mesh', id));
  assert.throws(() => uploads.getMetadata(project.id, 'mesh', id), status(404));
  assert.equal(store.db.prepare('SELECT COUNT(*) AS count FROM upload_removals').get()!.count, 1);
  rmSync(filename, { recursive: true });
  uploads.recoverDeletions();
  assert.equal(store.db.prepare('SELECT COUNT(*) AS count FROM upload_removals').get()!.count, 0);
});
