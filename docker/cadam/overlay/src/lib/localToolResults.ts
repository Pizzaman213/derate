type ToolJob = { signal: AbortSignal; run: () => Promise<void> };
type ToolQueue = { jobs: Map<string, ToolJob>; error: string | null; draining: boolean };

/** The SDK may continue only after the authoritative tool result was saved. */
export async function persistToolResult(
  signal: AbortSignal,
  persist: () => Promise<void>,
  apply: () => void,
): Promise<void> {
  signal.throwIfAborted();
  await persist();
  signal.throwIfAborted();
  apply();
}

/** Retain paused tool saves across editor navigation, without rerunning a compile. */
export class LocalToolResults {
  private queues = new Map<string, ToolQueue>();
  private listeners = new Set<() => void>();
  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };
  error(conversationId: string): string | null {
    return this.queues.get(conversationId)?.error ?? null;
  }
  pending(conversationId: string): boolean {
    return !!this.queues.get(conversationId)?.jobs.size;
  }
  clear(conversationId: string): void {
    this.queues.delete(conversationId);
    this.notify();
  }
  async submit(conversationId: string, key: string, job: ToolJob): Promise<void> {
    let queue = this.queues.get(conversationId);
    if (!queue) {
      queue = { jobs: new Map(), error: null, draining: false };
      this.queues.set(conversationId, queue);
    }
    queue.jobs.set(key, job);
    if (!queue.error) await this.retry(conversationId);
  }
  async retry(conversationId: string): Promise<void> {
    const queue = this.queues.get(conversationId);
    if (!queue || queue.draining) return;
    queue.draining = true;
    queue.error = null;
    this.notify();
    try {
      for (const [key, job] of queue.jobs) {
        if (this.queues.get(conversationId) !== queue) return;
        if (!job.signal.aborted) {
          try { await job.run(); }
          catch (error) {
            if (!job.signal.aborted) {
              queue.error = error instanceof Error ? error.message : 'This tool step could not be saved.';
              return;
            }
          }
        }
        queue.jobs.delete(key);
      }
    } finally {
      queue.draining = false;
      this.notify();
    }
  }
  private notify(): void { for (const listener of this.listeners) listener(); }
}
export const localToolResults = new LocalToolResults();
