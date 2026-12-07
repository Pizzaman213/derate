import type { AppUIMessage } from '../../shared/chatAi.ts';
import { collectStuckToolRecovery } from '../components/chat/stuckToolRecovery.ts';

type SavedChat = { status: string; messages: AppUIMessage[] };
const recoveredChats = new WeakMap<SavedChat, Promise<void>>();

/** Reconcile a loaded branch once, never a Chat/worker still alive in this page. */
export function recoverSavedChat(
  conversationId: string,
  chat: SavedChat,
  hasLiveWork: boolean,
  cancelTurn: (conversationId: string, turnId: string) => Promise<void>,
): Promise<void> {
  const existing = recoveredChats.get(chat);
  if (existing) return existing;
  if (hasLiveWork || chat.status === 'submitted' || chat.status === 'streaming') {
    const live = Promise.resolve();
    recoveredChats.set(chat, live);
    return live;
  }

  let turnId: string | undefined;
  for (let index = chat.messages.length - 1; index >= 0; index--) {
    if (chat.messages[index].role !== 'assistant') continue;
    turnId = chat.messages[index].metadata?.turnId;
    break;
  }
  const pending = (async () => {
    // A resolved build can still have an abandoned awaiting_tool continuation.
    // Cancelling completed turns is harmless; never infer durability from parts.
    if (turnId) await cancelTurn(conversationId, turnId);
    const stuck = collectStuckToolRecovery({ status: chat.status, messages: chat.messages });
    if (stuck.size) chat.messages = chat.messages.map((message) => stuck.has(message.id)
      ? { ...message, parts: stuck.get(message.id) as AppUIMessage['parts'] } : message);
  })();
  recoveredChats.set(chat, pending);
  // Failed reconciliation stays locked in the UI, but an explicit retry must
  // issue the remote cancellation again rather than cache the failed request.
  void pending.catch(() => {
    if (recoveredChats.get(chat) === pending) recoveredChats.delete(chat);
  });
  return pending;
}
