import { isDeepStrictEqual } from 'node:util';
import { realpathSync } from 'node:fs';
import { ZodError, type ZodType } from 'zod';
import {
  createConversationSchema, patchConversationSchema, insertMessageSchema,
  patchMessageSchema, startTurnSchema, uuidSchema, turnStepSchema,
  type CreateConversation, type PatchConversation, type InsertMessage, type PatchMessage,
  type HistoryConversation, type StartTurn, type Turn, type TurnState,
} from '../../shared/localApi.ts';
import type { Conversation, Message } from '../../shared/types.ts';
import { parametricArtifactSchema } from '../../shared/chatAi.ts';
import { LocalDatabase, localDatabase } from './localDatabase.ts';
import { isDanglingToolPart, resolveDanglingToolParts } from './chatToolPersistence.ts';

type Row = Record<string, unknown>;
export class LocalStoreError extends Error {
  readonly status: number;
  constructor(status: number, message: string) { super(message); this.status = status; }
}
export function parseLocal<T>(schema: ZodType<T>, value: unknown): T {
  try { return schema.parse(value); }
  catch (error) {
    if (error instanceof ZodError) throw new LocalStoreError(400, 'Malformed request');
    throw error;
  }
}
function missing(): never { throw new LocalStoreError(404, 'Not found'); }
function conflict(message: string): never { throw new LocalStoreError(409, message); }
function now() { return new Date().toISOString(); }
function decodeMessage(row: Row): Message {
  return { id: String(row.id), conversation_id: String(row.conversation_id),
    created_at: String(row.created_at), parent_message_id: row.parent_message_id as string | null,
    role: row.role as Message['role'], parts: JSON.parse(String(row.parts)),
    metadata: JSON.parse(String(row.metadata)), rating: Number(row.rating) };
}
function decodeConversation(row: Row): Conversation {
  return { id: String(row.id), user_id: String(row.user_id), title: String(row.title),
    type: 'parametric', created_at: String(row.created_at), updated_at: String(row.updated_at),
    current_message_leaf_id: row.current_message_leaf_id as string | null,
    settings: JSON.parse(String(row.settings)) };
}
export const MAX_TURN_STEPS = 60;
function isTool(part: Record<string, unknown>): boolean {
  return part.type === 'dynamic-tool' || (typeof part.type === 'string' && part.type.startsWith('tool-'));
}
/** A terminal artifact edit cannot resolve, replace, reorder or remove any tool result. */
function retainedArtifactEdit(incoming: PatchMessage['parts'], stored: Message['parts']): boolean {
  if (!incoming || incoming.length !== stored.length) return false;
  let artifact = false;
  return incoming.every((part, index) => {
    const prior = stored[index] as Record<string, unknown>;
    if (prior.type === 'tool-build_parametric_model' && prior.state === 'output-available' &&
        prior.output && typeof prior.output === 'object' && 'status' in prior.output && prior.output.status === 'success') {
      artifact = true;
      return parametricArtifactSchema.safeParse(part.input).success && isDeepStrictEqual({ ...part, input: prior.input }, prior);
    }
    return isDeepStrictEqual(part, prior);
  }) && artifact;
}
// Nitro can emit multiple copies of this module. Controllers must still be shared
// between the chat bundle and middleware's cancel/delete repository instance.
const abortRegistryKey = Symbol.for('cadam.localStore.turnAborts');
const processRegistry = globalThis as typeof globalThis & { [key: symbol]: Map<string, Set<AbortController>> | undefined };
const turnAborts = processRegistry[abortRegistryKey] ??= new Map<string, Set<AbortController>>();
export class LocalStore {
  readonly database: LocalDatabase;
  private readonly directory: string;
  constructor(database = localDatabase()) {
    this.database = database;
    this.directory = realpathSync(database.directory);
    database.db.exec(`
      CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        current_message_leaf_id TEXT REFERENCES messages(id) DEFERRABLE INITIALLY DEFERRED,
        settings TEXT NOT NULL, deleting INTEGER NOT NULL DEFAULT 0
      );
      CREATE TABLE IF NOT EXISTS turns (
        id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        model TEXT NOT NULL, parent_message_id TEXT REFERENCES messages(id),
        state TEXT NOT NULL CHECK(state IN ('running','awaiting_tool','completed','cancelled','failed')),
        steps INTEGER NOT NULL CHECK(steps BETWEEN 1 AND ${MAX_TURN_STEPS})
      );
      CREATE UNIQUE INDEX IF NOT EXISTS one_active_turn ON turns(conversation_id)
        WHERE state IN ('running','awaiting_tool');
      CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        parent_message_id TEXT REFERENCES messages(id), created_at TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('user','assistant')), parts TEXT NOT NULL,
        metadata TEXT NOT NULL, rating INTEGER NOT NULL DEFAULT 0,
        turn_id TEXT REFERENCES turns(id)
      );
      CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id);
      CREATE TABLE IF NOT EXISTS uploads (
        id TEXT NOT NULL, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, mime_type TEXT NOT NULL, original_name TEXT NOT NULL,
        storage_key TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(conversation_id,kind,id)
      );
      CREATE TABLE IF NOT EXISTS upload_removals (
        storage_key TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE
      );
    `);
  }
  get db() { return this.database.db; }
  requireConversation(id: string): Row {
    parseLocal(uuidSchema, id);
    const row = this.db.prepare('SELECT * FROM conversations WHERE id = ? AND user_id = ? AND deleting = 0')
      .get(id, this.database.ownerId);
    return row ?? missing();
  }
  private requireMessage(conversationId: string, id: string): Row {
    parseLocal(uuidSchema, id);
    const row = this.db.prepare('SELECT * FROM messages WHERE id = ? AND conversation_id = ?').get(id, conversationId);
    return row ?? missing();
  }
  private validateParent(conversationId: string, id: string | null) {
    if (id !== null) {
      const row = this.db.prepare('SELECT conversation_id FROM messages WHERE id = ?').get(id);
      if (!row) missing();
      if (row.conversation_id !== conversationId) throw new LocalStoreError(400, 'Message belongs to another project');
    }
  }
  private touch(id: string) { this.db.prepare('UPDATE conversations SET updated_at = ? WHERE id = ?').run(now(), id); }
  getConversation(id: string): Conversation { return decodeConversation(this.requireConversation(id)); }
  createConversation(input: CreateConversation): Conversation {
    const value = parseLocal(createConversationSchema, input);
    return this.database.transaction(() => {
      if (this.db.prepare('SELECT id FROM conversations WHERE id = ?').get(value.id)) conflict('Project ID already exists');
      const stamp = now();
      this.db.prepare(`INSERT INTO conversations(id,user_id,title,created_at,updated_at,settings)
        VALUES (?,?,?,?,?,?)`).run(value.id, this.database.ownerId, value.title, stamp, stamp, JSON.stringify(value.settings ?? null));
      return this.getConversation(value.id);
    });
  }
  patchConversation(id: string, input: PatchConversation): Conversation {
    const value = parseLocal(patchConversationSchema, input);
    return this.database.transaction(() => {
      const current = this.getConversation(id);
      if (value.current_message_leaf_id !== undefined && value.current_message_leaf_id !== current.current_message_leaf_id && this.activeTurn(id)) {
        conflict('Stop the active turn before switching branches');
      }
      if (value.current_message_leaf_id !== undefined) this.validateParent(id, value.current_message_leaf_id);
      const settings = value.settings === undefined ? current.settings :
        value.settings === null ? null : { ...current.settings, ...value.settings };
      this.db.prepare(`UPDATE conversations SET title = ?, settings = ?, current_message_leaf_id = ?, updated_at = ? WHERE id = ?`)
        .run(value.title ?? current.title, JSON.stringify(settings),
          value.current_message_leaf_id === undefined ? current.current_message_leaf_id : value.current_message_leaf_id, now(), id);
      return this.getConversation(id);
    });
  }
  listConversations(): HistoryConversation[] {
    const rows = this.db.prepare('SELECT * FROM conversations WHERE user_id = ? AND deleting = 0 ORDER BY updated_at DESC, rowid DESC')
      .all(this.database.ownerId);
    return rows.map((row) => {
      const first = this.db.prepare("SELECT * FROM messages WHERE conversation_id = ? AND role = 'user' ORDER BY rowid LIMIT 1").get(String(row.id));
      const parts = first ? decodeMessage(first).parts : [];
      const images: string[] = [];
      let mesh: string | undefined;
      const texts: string[] = [];
      for (const part of parts) {
        if (part.type === 'text') texts.push(part.text);
        if (part.type === 'file' && part.mediaType.startsWith('image/')) {
          try {
            const path = new URL(part.url, 'http://cadam.invalid').pathname;
            const prefix = `/cadam/api/conversations/${row.id}/uploads/reference/`;
            const objectId = path.startsWith(prefix) ? path.slice(prefix.length) : '';
            if (uuidSchema.safeParse(objectId).success) images.push(objectId);
          } catch { /* Non-owned references are not usable local History attachments. */ }
        }
        if (part.type === 'data-mesh-context') mesh = part.data.meshId;
      }
      return { ...decodeConversation(row), first_message: { text: texts.join('\n'), images, ...(mesh ? { mesh } : {}) },
        message_count: Number(this.db.prepare('SELECT COUNT(*) AS count FROM messages WHERE conversation_id = ?').get(String(row.id))!.count) };
    });
  }
  listMessages(conversationId: string): Message[] {
    this.requireConversation(conversationId);
    return this.db.prepare('SELECT * FROM messages WHERE conversation_id = ? ORDER BY rowid').all(conversationId).map(decodeMessage);
  }
  getBranch(conversationId: string, leafId: string | null): Message[] {
    this.requireConversation(conversationId);
    const result: Message[] = [];
    const seen = new Set<string>();
    let id = leafId;
    while (id !== null) {
      if (seen.has(id)) conflict('Invalid message tree');
      seen.add(id);
      const message = decodeMessage(this.requireMessage(conversationId, id));
      result.push(message);
      id = message.parent_message_id;
    }
    return result.reverse();
  }
  insertMessage(conversationId: string, input: InsertMessage, options: { turnId?: string; turnStep?: number } = {}): Message {
    const value = parseLocal(insertMessageSchema, input);
    return this.database.transaction(() => {
      this.requireConversation(conversationId);
      this.validateParent(conversationId, value.parent_message_id);
      let metadata = value.metadata ?? {};
      if (options.turnId) this.assertTurnStepWritable(conversationId, options.turnId, options.turnStep);
      const existing = this.db.prepare('SELECT * FROM messages WHERE id = ?').get(value.id);
      if (existing) {
        const stored = decodeMessage(existing);
        const comparable = { id: value.id, role: value.role, parent_message_id: value.parent_message_id,
          parts: value.parts, metadata: value.metadata ?? {}, rating: value.rating ?? 0 };
        if (stored.metadata?.inspectionObjectId !== undefined && comparable.metadata.inspectionObjectId === undefined) {
          comparable.metadata = { ...comparable.metadata, inspectionObjectId: stored.metadata.inspectionObjectId };
        }
        const { conversation_id, created_at: _stamp, ...old } = stored;
        if (conversation_id !== conversationId || !isDeepStrictEqual(old, comparable)) conflict('Message ID already has different contents');
        return stored;
      }
      if (value.role === 'user' && this.activeTurn(conversationId)) conflict('A turn is already active');
      if (value.role === 'assistant' && !options.turnId) {
        if (this.activeTurn(conversationId)) conflict('Turn ID is required for assistant messages');
        const candidates = this.db.prepare("SELECT * FROM messages WHERE conversation_id = ? AND role = 'assistant' AND parent_message_id IS ?")
          .all(conversationId, value.parent_message_id);
        const source = candidates.find((candidate) => {
          const message = decodeMessage(candidate);
          if (candidate.turn_id && this.getTurn(conversationId, String(candidate.turn_id)).state !== 'completed') return false;
          return isDeepStrictEqual(message.parts, value.parts) && isDeepStrictEqual(message.metadata, value.metadata ?? {});
        });
        if (!source) conflict('Assistant restoration must exactly copy a completed sibling');
        const original = decodeMessage(source);
        const inspectionId = original.metadata?.inspectionObjectId ?? original.id;
        if (typeof inspectionId === 'string' && uuidSchema.safeParse(inspectionId).success &&
            this.db.prepare("SELECT id FROM uploads WHERE conversation_id = ? AND kind = 'inspection' AND id = ?")
              .get(conversationId, inspectionId)) {
          metadata = { ...metadata, inspectionObjectId: inspectionId };
        }
      }
      this.db.prepare(`INSERT INTO messages(id,conversation_id,parent_message_id,created_at,role,parts,metadata,rating,turn_id)
        VALUES (?,?,?,?,?,?,?,?,?)`).run(value.id, conversationId, value.parent_message_id, now(), value.role,
          JSON.stringify(value.parts), JSON.stringify(metadata), value.rating ?? 0, options.turnId ?? null);
      this.db.prepare('UPDATE conversations SET current_message_leaf_id = ?, updated_at = ? WHERE id = ?')
        .run(value.id, now(), conversationId);
      return decodeMessage(this.requireMessage(conversationId, value.id));
    });
  }
  patchMessage(conversationId: string, id: string, input: PatchMessage, options: { modelResponse?: boolean } = {}): Message {
    const value = parseLocal(patchMessageSchema, input);
    return this.database.transaction(() => {
      this.requireConversation(conversationId);
      const row = this.requireMessage(conversationId, id);
      const old = decodeMessage(row);
      let parts = value.parts;
      const turn = value.turnId ? this.assertTurnStepWritable(conversationId, value.turnId, value.turnStep) : undefined;
      if (turn && row.turn_id !== value.turnId) conflict('Message does not belong to this turn');
      if (value.metadata?.inspectionObjectId !== undefined &&
          value.metadata.inspectionObjectId !== old.metadata?.inspectionObjectId) conflict('Inspection association is server owned');
      if (old.metadata?.originalCode !== undefined && value.metadata?.originalCode !== undefined &&
          value.metadata.originalCode !== old.metadata.originalCode) conflict('The original model code cannot be changed');
      if (!turn && parts !== undefined) {
        const terminal = row.turn_id && ['cancelled', 'failed'].includes(this.getTurn(conversationId, String(row.turn_id)).state);
        if (this.activeTurn(conversationId) || (terminal ? !retainedArtifactEdit(parts, old.parts) :
          parts.some((part) => {
            if (!isTool(part)) return false;
            const prior = (old.parts as Array<Record<string, unknown>>).find((item) => item.toolCallId === part.toolCallId);
            return !prior || prior.state !== part.state || !isDeepStrictEqual(prior.output, part.output);
          }))) conflict('A current turn ID is required for tool writes');
      }
      if (turn && parts) {
        // A browser callback may only have seen the first call of a multi-tool step.
        // Never let its partial snapshot remove calls already advertised by the server.
        const incoming = parts.map((part) => {
          if (!isTool(part)) return part;
          const prior = (old.parts as Array<Record<string, unknown>>).find((candidate) =>
            isTool(candidate) && candidate.toolCallId === part.toolCallId);
          if (!prior) return part;
          if (prior.state === 'output-available' || prior.state === 'output-error') return prior as typeof part;
          if (prior.state === 'input-available') {
            if (part.state === 'input-streaming') return prior as typeof part;
            return { ...part, input: prior.input };
          }
          return part;
        });
        if (options.modelResponse) {
          const missing = old.parts.filter((part) => {
            if (!isTool(part) || !('toolCallId' in part)) return false;
            const toolCallId = part.toolCallId;
            return !incoming.some((candidate) => isTool(candidate) && candidate.toolCallId === toolCallId);
          });
          parts = [...incoming, ...missing];
        } else {
          // Browser snapshots can lag final streamed prose even within the same round.
          // Only the server response owns non-tool parts and their ordering.
          const results = incoming.filter(isTool);
          parts = old.parts.map((part) => {
            if (!isTool(part) || !('toolCallId' in part)) return part;
            const toolCallId = part.toolCallId;
            return results.find((candidate) => candidate.toolCallId === toolCallId) ?? part;
          });
          for (const part of results) {
            if (!old.parts.some((prior) => 'toolCallId' in prior && prior.toolCallId === part.toolCallId)) parts.push(part);
          }
        }
      }
      this.db.prepare('UPDATE messages SET parts = ?, metadata = ?, rating = ? WHERE id = ?')
        .run(JSON.stringify(parts ?? old.parts), JSON.stringify({ ...old.metadata, ...value.metadata }), value.rating ?? old.rating, id);
      // Running means the server has not advertised its complete set of calls yet.
      // Only a finished step can become terminal from browser tool persistence.
      if (turn?.state === 'awaiting_tool' && parts && !parts.some(isDanglingToolPart) &&
          parts.some((part) => part.type === 'tool-answer_user' && part.state === 'output-available')) {
        this.db.prepare("UPDATE turns SET state = 'completed' WHERE id = ?").run(turn.id);
      }
      this.touch(conversationId);
      return decodeMessage(this.requireMessage(conversationId, id));
    });
  }
  private activeTurn(conversationId: string): Row | undefined {
    return this.db.prepare("SELECT * FROM turns WHERE conversation_id = ? AND state IN ('running','awaiting_tool')").get(conversationId);
  }
  getTurn(conversationId: string, id: string): Turn {
    this.requireConversation(conversationId);
    parseLocal(uuidSchema, id);
    const row = this.db.prepare('SELECT * FROM turns WHERE id = ? AND conversation_id = ?').get(id, conversationId);
    if (!row) missing();
    return { id: String(row.id), conversation_id: conversationId, model: String(row.model),
      parent_message_id: row.parent_message_id as string | null, state: row.state as TurnState, steps: Number(row.steps) };
  }
  startTurn(conversationId: string, input: StartTurn): Turn {
    const value = parseLocal(startTurnSchema, input);
    return this.database.transaction(() => {
      this.requireConversation(conversationId);
      this.validateParent(conversationId, value.parent_message_id);
      if (this.activeTurn(conversationId)) conflict('A turn is already active');
      if (this.db.prepare('SELECT id FROM turns WHERE id = ?').get(value.id)) conflict('Turn ID already exists');
      this.db.prepare("INSERT INTO turns(id,conversation_id,model,parent_message_id,state,steps) VALUES (?,?,?,?,'running',1)")
        .run(value.id, conversationId, value.model, value.parent_message_id);
      return this.getTurn(conversationId, value.id);
    });
  }
  assertTurnWritable(conversationId: string, id: string): Turn {
    const turn = this.getTurn(conversationId, id);
    if (!['running', 'awaiting_tool'].includes(turn.state)) conflict('Turn is no longer active');
    const latest = this.db.prepare('SELECT id FROM turns WHERE conversation_id = ? ORDER BY rowid DESC LIMIT 1').get(conversationId);
    if (latest?.id !== id) conflict('Stale turn');
    return turn;
  }
  assertTurnStepWritable(conversationId: string, id: string, step: number | undefined): Turn {
    const expected = parseLocal(turnStepSchema, step);
    const turn = this.assertTurnWritable(conversationId, id);
    if (turn.steps !== expected) conflict('Stale turn step');
    return turn;
  }
  continueTurn(conversationId: string, id: string): Turn {
    const turn = this.database.transaction(() => {
      const current = this.assertTurnWritable(conversationId, id);
      if (current.state !== 'awaiting_tool') conflict('Turn is not awaiting tool continuation');
      const messages = this.db.prepare('SELECT * FROM messages WHERE turn_id = ?').all(id);
      if (messages.some((row) => decodeMessage(row).parts.some(isDanglingToolPart))) {
        conflict('Tool outputs have not all been saved');
      }
      if (current.steps >= MAX_TURN_STEPS) {
        this.db.prepare("UPDATE turns SET state = 'failed' WHERE id = ?").run(id);
        this.sanitizeTerminalTools(id);
        return null;
      }
      this.db.prepare("UPDATE turns SET steps = steps + 1, state = 'running' WHERE id = ?").run(id);
      return this.getTurn(conversationId, id);
    });
    if (!turn) { this.abortTurn(conversationId, id); conflict('The 60-step CAD turn limit was reached. Start a new request to continue.'); }
    return turn;
  }
  setTurnState(conversationId: string, id: string, state: 'awaiting_tool' | 'completed' | 'failed'): Turn {
    return this.database.transaction(() => {
      this.assertTurnWritable(conversationId, id);
      this.db.prepare('UPDATE turns SET state = ? WHERE id = ?').run(state, id);
      if (state === 'failed') this.sanitizeTerminalTools(id);
      return this.getTurn(conversationId, id);
    });
  }
  registerTurnAbort(conversationId: string, id: string, controller: AbortController): () => void {
    this.assertTurnWritable(conversationId, id);
    const key = `${this.directory}:${conversationId}:${id}`;
    const entries = turnAborts.get(key) ?? new Set<AbortController>();
    entries.add(controller);
    turnAborts.set(key, entries);
    return () => { entries.delete(controller); if (!entries.size) turnAborts.delete(key); };
  }
  private abortTurn(conversationId: string, id: string) {
    const key = `${this.directory}:${conversationId}:${id}`;
    const entries = turnAborts.get(key);
    turnAborts.delete(key);
    for (const controller of entries ?? []) controller.abort();
  }
  cancelTurn(conversationId: string, id: string): void {
    this.database.transaction(() => {
      const turn = this.getTurn(conversationId, id);
      if (['running', 'awaiting_tool'].includes(turn.state)) this.db.prepare("UPDATE turns SET state = 'cancelled' WHERE id = ?").run(id);
      this.sanitizeTerminalTools(id);
    });
    this.abortTurn(conversationId, id);
  }
  recoverInterruptedTurns(): void {
    this.database.transaction(() => {
      this.db.prepare("UPDATE turns SET state = 'failed' WHERE state IN ('running','awaiting_tool')").run();
      this.sanitizeTerminalTools();
    });
  }
  private sanitizeTerminalTools(turnId?: string): void {
    const rows = this.db.prepare(`SELECT messages.* FROM messages JOIN turns ON turns.id = messages.turn_id
      WHERE turns.state IN ('failed','cancelled') AND (? IS NULL OR turns.id = ?)`).all(turnId ?? null, turnId ?? null);
    for (const row of rows) {
      const message = decodeMessage(row);
      if (!message.parts.some(isDanglingToolPart)) continue;
      this.db.prepare('UPDATE messages SET parts = ? WHERE id = ?')
        .run(JSON.stringify(resolveDanglingToolParts(message.parts)), message.id);
    }
  }
  tombstoneConversation(id: string): void {
    parseLocal(uuidSchema, id);
    const turns = this.database.transaction(() => {
      const row = this.db.prepare('SELECT * FROM conversations WHERE id = ? AND user_id = ?').get(id, this.database.ownerId);
      if (!row) missing();
      this.db.prepare('UPDATE conversations SET deleting = 1 WHERE id = ?').run(id);
      const active = this.db.prepare("SELECT id FROM turns WHERE conversation_id = ? AND state IN ('running','awaiting_tool')").all(id);
      this.db.prepare("UPDATE turns SET state = 'cancelled' WHERE conversation_id = ? AND state IN ('running','awaiting_tool')").run(id);
      return active;
    });
    for (const turn of turns) this.abortTurn(id, String(turn.id));
  }
  finishDeletion(id: string): void {
    this.database.transaction(() => {
      const row = this.db.prepare('SELECT deleting FROM conversations WHERE id = ?').get(id);
      if (!row) return;
      if (!row.deleting) conflict('Project has not been marked for deletion');
      // Remove circular message/turn links before the cascading project deletion.
      this.db.prepare('UPDATE conversations SET current_message_leaf_id = NULL WHERE id = ?').run(id);
      this.db.prepare('UPDATE turns SET parent_message_id = NULL WHERE conversation_id = ?').run(id);
      this.db.prepare('UPDATE messages SET turn_id = NULL, parent_message_id = NULL WHERE conversation_id = ?').run(id);
      this.db.prepare('DELETE FROM conversations WHERE id = ?').run(id);
    });
  }
  pendingDeletions(): string[] {
    return this.db.prepare('SELECT id FROM conversations WHERE deleting = 1').all().map((row) => String(row.id));
  }
}
let singleton: LocalStore | undefined;
export function localStore(): LocalStore { return singleton ??= new LocalStore(); }
