import type { AppUIMessage, ConversationTurn } from '../../shared/chatAi.ts';

export type ActiveChatTurn = Omit<ConversationTurn, 'conversationId'>;
export type ChatTurnUpdate = ConversationTurn;
type TurnState = {
  epoch: number;
  model: string;
  turnId: string | null;
  step: number | null;
  cancelled: boolean;
  controller: AbortController;
};

/** Conversation state outlives mounted editors, just like the cached SDK Chat. */
export class LocalChatState {
  private turns = new Map<string, TurnState>();
  private queued = new Map<string, AppUIMessage>();
  private nextEpoch = 0;

  begin(conversationId: string, model: string): void {
    if (!model) throw new Error('Select an available model before generating.');
    const previous = this.turns.get(conversationId);
    previous?.controller.abort();
    this.queued.delete(conversationId);
    this.turns.set(conversationId, {
      epoch: ++this.nextEpoch, model, turnId: null, step: null,
      cancelled: false, controller: new AbortController(),
    });
  }

  epoch(conversationId: string): number {
    return this.require(conversationId).epoch;
  }

  isCurrent(conversationId: string, epoch: number, step?: number): boolean {
    const state = this.turns.get(conversationId);
    return !!state && state.epoch === epoch && !state.cancelled &&
      (step === undefined || state.step === step);
  }

  request(conversationId: string) {
    const state = this.require(conversationId);
    if (state.cancelled) throw new Error('This turn was stopped. Send a new message or retry.');
    return state.turnId
      ? { conversationId, turnId: state.turnId }
      : { conversationId, model: state.model };
  }

  receive(conversationId: string, data: unknown, epoch?: number): boolean {
    if (!data || typeof data !== 'object') return false;
    const update = data as Partial<ChatTurnUpdate>;
    const state = this.turns.get(conversationId);
    if (!state || state.cancelled || (epoch !== undefined && epoch !== state.epoch) ||
      update.conversationId !== conversationId || update.model !== state.model ||
      typeof update.turnId !== 'string' || !update.turnId ||
      (state.turnId !== null && state.turnId !== update.turnId) ||
      typeof update.step !== 'number' || !Number.isSafeInteger(update.step) || update.step <= 0 ||
      (state.step !== null && update.step < state.step)) return false;
    if (state.step !== null && state.step !== update.step) {
      state.controller.abort();
      state.controller = new AbortController();
    }
    state.turnId = update.turnId;
    state.step = update.step;
    return true;
  }

  active(conversationId: string): ActiveChatTurn | null {
    const state = this.turns.get(conversationId);
    return state?.turnId && state.step !== null && !state.cancelled
      ? { turnId: state.turnId, model: state.model, step: state.step } : null;
  }

  signal(conversationId: string, turnId: string, step: number): AbortSignal {
    const state = this.require(conversationId);
    if (state.cancelled || state.turnId !== turnId || state.step !== step) {
      throw new Error('This tool belongs to a stopped or stale turn.');
    }
    return state.controller.signal;
  }

  cancel(conversationId: string): ActiveChatTurn | null {
    const state = this.turns.get(conversationId);
    if (!state) return null;
    const active = this.active(conversationId);
    state.cancelled = true;
    state.controller.abort();
    this.queued.delete(conversationId);
    return active;
  }

  forget(conversationId: string): void {
    this.turns.get(conversationId)?.controller.abort();
    this.turns.delete(conversationId);
    this.queued.delete(conversationId);
  }
  queue(conversationId: string, message: AppUIMessage): void {
    const previous = this.queued.get(conversationId);
    if (previous && previous.id !== message.id) throw new Error('An initial message is already queued.');
    this.queued.set(conversationId, message);
  }

  takeQueued(conversationId: string, callbacksReady: boolean): AppUIMessage | null {
    if (!callbacksReady) return null;
    const message = this.queued.get(conversationId) ?? null;
    this.queued.delete(conversationId);
    return message;
  }

  private require(conversationId: string): TurnState {
    const state = this.turns.get(conversationId);
    if (!state) throw new Error('Begin a new chat turn before generating.');
    return state;
  }
}

export const localChatState = new LocalChatState();
