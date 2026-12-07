import { randomUUID } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import type { AppUIMessage } from '../../shared/chatAi.ts';
import type { Turn } from '../../shared/localApi.ts';
import { asParametricParts, cleanAssistantText } from '../../shared/parametricParts.ts';
import { decidePersistAction, hasPendingClientToolCall } from './chatToolPersistence.ts';
import { LocalStore, LocalStoreError, MAX_TURN_STEPS } from './localStore.ts';

export type ReservedTurn = { turn: Turn; assistantId: string; continuation: boolean };
/** Capture only a validated awaiting continuation before asynchronous preflight starts. */
export function continuationSnapshot(store: LocalStore, conversationId: string, leafId: string, turnId: string): Turn {
  const prior = store.assertTurnWritable(conversationId, turnId);
  if (prior.state !== 'awaiting_tool') throw new LocalStoreError(409, 'Turn is not awaiting tool continuation');
  const leaf = store.getBranch(conversationId, leafId).at(-1);
  if (leaf?.role !== 'assistant' || leaf.metadata?.turnId !== prior.id) throw new LocalStoreError(409, 'The current branch does not belong to this turn.');
  return prior;
}
export function reserveTurn(store: LocalStore, conversationId: string, leafId: string, model: string, turnId?: string): ReservedTurn {
  // Let the repository commit its durable ceiling failure before returning its explicit error.
  if (turnId && store.getTurn(conversationId, turnId).steps >= MAX_TURN_STEPS) store.continueTurn(conversationId, turnId);
  return store.database.transaction(() => {
    const conversation = store.getConversation(conversationId);
    if (conversation.current_message_leaf_id !== leafId) throw new LocalStoreError(409, 'The selected branch changed. Retry the request.');
    const branch = store.getBranch(conversationId, leafId);
    const leaf = branch.at(-1);
    if (!leaf) throw new LocalStoreError(400, 'Save a user message before generating.');
    if (turnId) {
      continuationSnapshot(store, conversationId, leafId, turnId);
      return { turn: store.continueTurn(conversationId, turnId), assistantId: leaf.id, continuation: true };
    }
    if (leaf.role !== 'user') throw new LocalStoreError(409, 'Start a new user request or continue the current tool turn.');
    const turn = store.startTurn(conversationId, { id: randomUUID(), model, parent_message_id: leafId });
    const assistantId = randomUUID();
    store.insertMessage(conversationId, { id: assistantId, role: 'assistant', parent_message_id: leafId,
      parts: [], metadata: { model: turn.model, turnId: turn.id } }, { turnId: turn.id, turnStep: turn.steps });
    return { turn, assistantId, continuation: false };
  });
}
export function snapshotWritable(store: LocalStore, turn: Turn): boolean {
  try {
    const current = store.assertTurnWritable(turn.conversation_id, turn.id);
    return current.steps === turn.steps;
  } catch { return false; }
}
function finalizedParts(parts: AppUIMessage['parts']): AppUIMessage['parts'] {
  return parts.map((part) => part.type === 'text' ? { ...part, text: cleanAssistantText(part.text), state: 'done' as const }
    : part.type === 'reasoning' ? { ...part, state: 'done' as const } : part);
}
export function persistTurnResponse(store: LocalStore, turn: Turn, assistantId: string, response: AppUIMessage, continuation: boolean): 'stale' | 'awaiting_tool' | 'completed' | 'failed' {
  return store.database.transaction(() => {
    if (!snapshotWritable(store, turn)) return 'stale';
    if (response.id !== assistantId) throw new LocalStoreError(409, 'The response message does not match the reserved assistant.');
    const stored = store.listMessages(turn.conversation_id).find((message) => message.id === assistantId)!;
    const parts = finalizedParts(response.parts);
    const pending = hasPendingClientToolCall(parts);
    const action = decidePersistAction({ isContinuation: continuation, hasPendingToolCall: pending });
    const storedParts = asParametricParts(stored.parts);
    // Skip identical continuations, never newly streamed prose or step markers.
    // Repository reconciliation protects browser-resolved tools during every merge.
    const writableParts = action === 'skip' && isDeepStrictEqual(parts, storedParts) ? undefined : parts;
    // Reserved fresh rows adapt insert to patch.
    store.patchMessage(turn.conversation_id, assistantId, {
      ...(writableParts ? { parts: writableParts } : {}),
      metadata: { model: turn.model, turnId: turn.id }, turnId: turn.id, turnStep: turn.steps,
    }, { modelResponse: true });
    if (!snapshotWritable(store, turn)) return 'stale';
    if (parts.some((part) => 'state' in part && part.state === 'input-streaming')) {
      store.setTurnState(turn.conversation_id, turn.id, 'failed');
      return 'failed';
    }
    const savedParts = asParametricParts(store.listMessages(turn.conversation_id).find((message) => message.id === assistantId)!.parts);
    const unresolved = hasPendingClientToolCall(savedParts);
    const answered = savedParts.some((part) => part.type === 'tool-answer_user' && part.state === 'output-available');
    const state = unresolved || (pending && !answered) ? 'awaiting_tool' : 'completed';
    // All calls are now advertised; early browser output remains authoritative.
    store.setTurnState(turn.conversation_id, turn.id, state);
    return state;
  });
}
export function failTurnSnapshot(store: LocalStore, turn: Turn): void {
  if (snapshotWritable(store, turn)) store.setTurnState(turn.conversation_id, turn.id, 'failed');
}
export function safeModelError(error: unknown): string {
  const status = typeof error === 'object' && error !== null && 'statusCode' in error ? error.statusCode : undefined;
  if (status === 401 || status === 403) return 'The model request was refused by derate. Check the app key and model access.';
  if (status === 429) return 'The model is rate limited. Wait and retry the request.';
  if (error instanceof Error && (error.name === 'AbortError' || error.name === 'TimeoutError')) return 'The model request was stopped or timed out. Retry when ready.';
  return 'The model request failed or returned an invalid stream. Retry the request; the last completed model has been retained.';
}
