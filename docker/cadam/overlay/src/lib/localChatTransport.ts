import { DefaultChatTransport, type ChatTransport } from 'ai';
import type { AppUIMessage } from '@shared/chatAi';
import { apiJson, apiUrl } from '@/services/api';
import { localChatState, type ChatTurnUpdate } from './localChatState';
import { localToolResults } from './localToolResults';

export function beginChatTurn(conversationId: string, model: string): void {
  localChatState.begin(conversationId, model);
  localToolResults.clear(conversationId);
}
export function activeChatTurn(conversationId: string) {
  return localChatState.active(conversationId);
}
export function receiveChatTurn(conversationId: string, data: unknown): boolean {
  return localChatState.receive(conversationId, data);
}
export function chatTurnSignal(conversationId: string, turnId: string, step: number): AbortSignal {
  return localChatState.signal(conversationId, turnId, step);
}
export function cancelChatTurnLocally(conversationId: string): void {
  localChatState.cancel(conversationId);
  localToolResults.clear(conversationId);
}
export async function cancelRemoteTurn(conversationId: string, turnId: string): Promise<void> {
  await apiJson(`conversations/${conversationId}/turns/${turnId}/cancel`, { method: 'POST' });
}
export async function stopLocalChatTurn(conversationId: string): Promise<void> {
  const turn = localChatState.cancel(conversationId);
  localToolResults.clear(conversationId);
  if (turn) await cancelRemoteTurn(conversationId, turn.turnId);
}

/** No model is captured by the cached transport; only begin selects the next one. */
export function createLocalChatTransport(conversationId: string): ChatTransport<AppUIMessage> {
  const transport = new DefaultChatTransport<AppUIMessage>({
    api: apiUrl('parametric-chat'), credentials: 'same-origin',
    prepareSendMessagesRequest: ({ body }) => ({ body: body ?? {} }),
  });
  return {
    async sendMessages(options) {
      const epoch = localChatState.epoch(conversationId);
      const body = localChatState.request(conversationId);
      const stream = await transport.sendMessages({ ...options, body });
      let streamStep: number | undefined;
      let rejected = false;
      return stream.pipeThrough(new TransformStream({
        async transform(chunk, controller) {
          if (chunk.type === 'data-turn') {
            if (!localChatState.receive(conversationId, chunk.data, epoch)) {
              rejected = true;
              // Only a stopped/superseded request needs remote cancellation.
              // Older rounds of the current turn must not cancel its new round.
              const late = chunk.data as Partial<ChatTurnUpdate> | undefined;
              if (!localChatState.isCurrent(conversationId, epoch) &&
                late?.conversationId === conversationId && typeof late.turnId === 'string' && late.turnId) {
                await cancelRemoteTurn(conversationId, late.turnId);
              }
              return;
            }
            streamStep = localChatState.active(conversationId)!.step;
          }
          if (!rejected && localChatState.isCurrent(conversationId, epoch, streamStep)) controller.enqueue(chunk);
        },
      }));
    },
    // This application has no resumable server streams; cached Chat/worker
    // instances, not an unauthenticated reconnect URL, preserve navigation.
    async reconnectToStream() { return null; },
  };
}
