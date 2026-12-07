import { mkdirSync, writeFileSync, renameSync, rmSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { MAX_UPLOAD_BYTES, uploadKindSchema, uuidSchema, type UploadKind, type UploadMetadata } from '../../shared/localApi.ts';
import { LocalStore, LocalStoreError, localStore, parseLocal } from './localStore.ts';
import { imageInfo } from './localImageValidation.ts';

function invalid(message: string): never { throw new LocalStoreError(400, message); }
function validateStl(bytes: Buffer): void {
  if (bytes.length >= 84 && 84 + bytes.readUInt32LE(80) * 50 === bytes.length && bytes.readUInt32LE(80) > 0) {
    for (let at = 84; at < bytes.length; at += 50) {
      for (let field = 0; field < 48; field += 4) if (!Number.isFinite(bytes.readFloatLE(at + field))) invalid('STL contains non-finite coordinates');
    }
    return;
  }
  const text = bytes.toString('utf8').trim();
  const number = '[+-]?(?:\\d+\\.?\\d*|\\.\\d+)(?:[eE][+-]?\\d+)?';
  const triple = `${number}\\s+${number}\\s+${number}`;
  const facet = new RegExp(`facet\\s+normal\\s+${triple}\\s+outer\\s+loop\\s+(?:vertex\\s+${triple}\\s+){3}endloop\\s+endfacet`, 'g');
  if (!/^solid(?:\s|$)/.test(text) || !/endsolid(?:\s.*)?$/.test(text)) invalid('Upload must contain a binary or ASCII STL model');
  const body = text.replace(/^solid[^\r\n]*[\r\n]+/, '').replace(/endsolid(?:\s.*)?$/, '').trim();
  const facets = body.match(facet);
  if (!facets?.length || body.replace(facet, '').trim()) invalid('STL facets are malformed');
  for (const value of body.match(new RegExp(number, 'g')) ?? []) if (!Number.isFinite(Number(value))) invalid('STL contains non-finite coordinates');
}
function metadata(row: Record<string, unknown>): UploadMetadata {
  return { id: String(row.id), conversation_id: String(row.conversation_id), kind: row.kind as UploadKind,
    mime_type: String(row.mime_type), original_name: String(row.original_name), size: Number(row.size), created_at: String(row.created_at) };
}
export class LocalUploads {
  readonly store: LocalStore;
  readonly vision: boolean;
  constructor(store = localStore(), vision = process.env.CADAM_VISION === 'true') {
    this.store = store;
    this.vision = vision;
  }
  private directory(conversationId: string) { return join(this.store.database.directory, 'uploads', conversationId); }
  private row(conversationId: string, kind: UploadKind, id: string) {
    this.store.requireConversation(conversationId);
    parseLocal(uploadKindSchema, kind);
    parseLocal(uuidSchema, id);
    const row = this.store.db.prepare('SELECT * FROM uploads WHERE conversation_id = ? AND kind = ? AND id = ?').get(conversationId, kind, id);
    if (!row) throw new LocalStoreError(404, 'Upload not found');
    return row;
  }
  getMetadata(conversationId: string, kind: UploadKind, id: string): UploadMetadata {
    return metadata(this.row(conversationId, kind, id));
  }
  get(conversationId: string, kind: UploadKind, id: string): { metadata: UploadMetadata; bytes: Buffer } {
    const row = this.row(conversationId, kind, id);
    return { metadata: metadata(row), bytes: readFileSync(join(this.directory(conversationId), String(row.storage_key))) };
  }
  put(conversationId: string, kind: UploadKind, id: string, bytes: Buffer, options: { mimeType: string; filename: string; turnId?: string; turnStep?: number }): UploadMetadata {
    parseLocal(uuidSchema, id);
    parseLocal(uploadKindSchema, kind);
    this.store.requireConversation(conversationId);
    if (!bytes.length || bytes.length > MAX_UPLOAD_BYTES) invalid('Upload must be nonempty and at most 100 MiB');
    if (!options.filename || options.filename.length > 1024 || /[\x00-\x1f\x7f]/.test(options.filename)) invalid('Invalid display filename');
    if (kind === 'reference' && !this.vision) invalid('Image references are disabled. Enable CADAM_VISION with an image-capable model to use them.');
    const declared = options.mimeType.split(';')[0]!.trim().toLowerCase();
    let mime: string;
    if (kind === 'mesh') {
      if (!['model/stl', 'application/sla', 'application/octet-stream', 'text/plain'].includes(declared)) invalid('Only uploaded STL context is supported');
      validateStl(bytes);
      mime = 'model/stl';
    } else {
      const info = imageInfo(bytes);
      if (declared !== info.mime) invalid('Content-Type does not match the image bytes');
      if (!info.width || !info.height) invalid('Image dimensions must be positive');
      if (kind === 'reference' && (info.width < 256 || info.height < 256)) invalid('Reference images must be at least 256 by 256 pixels');
      mime = info.mime;
    }
    const directory = this.directory(conversationId);
    const storageKey = randomUUID();
    const temporary = join(directory, `${storageKey}.tmp`);
    const destination = join(directory, storageKey);
    let previous: string | undefined;
    try {
      return this.store.database.transaction(() => {
        this.store.requireConversation(conversationId);
        if (kind === 'inspection' || kind === 'thumbnail') {
          if (!options.turnId) throw new LocalStoreError(409, 'A current turn ID is required for generated images');
          this.store.assertTurnStepWritable(conversationId, options.turnId, options.turnStep);
          const assistant = this.store.db.prepare("SELECT turn_id FROM messages WHERE id = ? AND conversation_id = ? AND role = 'assistant'")
            .get(id, conversationId);
          if (!assistant || assistant.turn_id !== options.turnId) {
            throw new LocalStoreError(409, 'Generated image must belong to an assistant message in this turn');
          }
        } else if (options.turnId) this.store.assertTurnStepWritable(conversationId, options.turnId, options.turnStep);
        const old = this.store.db.prepare('SELECT storage_key, created_at FROM uploads WHERE conversation_id = ? AND kind = ? AND id = ?').get(conversationId, kind, id);
        previous = old ? String(old.storage_key) : undefined;
        mkdirSync(directory, { recursive: true, mode: 0o700 });
        writeFileSync(temporary, bytes, { flag: 'wx', mode: 0o600 });
        renameSync(temporary, destination);
        this.store.db.prepare(`INSERT INTO uploads(id,conversation_id,kind,mime_type,original_name,storage_key,size,created_at)
          VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(conversation_id,kind,id) DO UPDATE SET
          mime_type=excluded.mime_type, original_name=excluded.original_name, storage_key=excluded.storage_key, size=excluded.size`)
          .run(id, conversationId, kind, mime, options.filename, storageKey, bytes.length, old ? String(old.created_at) : new Date().toISOString());
        return this.getMetadata(conversationId, kind, id);
      });
    } catch (error) {
      rmSync(temporary, { force: true });
      rmSync(destination, { force: true });
      throw error;
    } finally {
      // A superseded immutable file is never the one a reader can currently address.
      if (previous && this.store.db.prepare('SELECT storage_key FROM uploads WHERE conversation_id = ? AND kind = ? AND id = ?').get(conversationId, kind, id)?.storage_key === storageKey) {
        try { rmSync(join(directory, previous), { force: true }); } catch { /* Project deletion retries cleanup of unreferenced files. */ }
      }
    }
  }
  remove(conversationId: string, kind: UploadKind, id: string): void {
    const storageKey = this.store.database.transaction(() => {
      const row = this.row(conversationId, kind, id);
      this.store.db.prepare('INSERT INTO upload_removals(storage_key,conversation_id) VALUES (?,?)')
        .run(String(row.storage_key), conversationId);
      this.store.db.prepare('DELETE FROM uploads WHERE conversation_id = ? AND kind = ? AND id = ?').run(conversationId, kind, id);
      return String(row.storage_key);
    });
    this.finishUploadRemoval(conversationId, storageKey);
  }
  private finishUploadRemoval(conversationId: string, storageKey: string): void {
    rmSync(join(this.directory(conversationId), storageKey), { force: true });
    this.store.db.prepare('DELETE FROM upload_removals WHERE storage_key = ?').run(storageKey);
  }
  deleteConversation(conversationId: string): void {
    this.store.tombstoneConversation(conversationId);
    rmSync(this.directory(conversationId), { recursive: true, force: true });
    this.store.finishDeletion(conversationId);
  }
  recoverDeletions(): void {
    for (const row of this.store.db.prepare('SELECT * FROM upload_removals').all()) {
      this.finishUploadRemoval(String(row.conversation_id), String(row.storage_key));
    }
    for (const id of this.store.pendingDeletions()) {
      rmSync(this.directory(id), { recursive: true, force: true });
      this.store.finishDeletion(id);
    }
  }
}
let singleton: LocalUploads | undefined;
export function localUploads(): LocalUploads { return singleton ??= new LocalUploads(); }
