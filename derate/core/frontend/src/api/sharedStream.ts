// One live stream per browser, however many tabs are open.
//
// Every tab used to open its own `EventSource` on `/api/metrics/stream` and hold
// it for as long as the tab existed. The coordinator is served over HTTP/1.1,
// where a browser allows six connections to one host across ALL its tabs, so
// five open tabs left one socket for every request of every tab. Requests then
// crossed one at a time, a tab's `/api/cluster` read never landed, and the
// Models board and the Cluster tab drew no machines -- with every response a
// 200 and no console error. Measured on spark-26af on 2026-12-10: six
// connections from one browser, five of them streams the browser had sent
// nothing on for twenty minutes.
//
// So one tab -- the holder of a Web Lock -- opens the stream and republishes
// each frame and state change on a BroadcastChannel; every other tab listens
// there. Closing or discarding the holder releases its lock, and the next tab
// in the lock's queue opens the stream: the browser does the handover, no
// heartbeat is needed for it. The one case a lock cannot see is a holder that
// is alive but silent (a frozen background tab), so a tab the operator is
// LOOKING AT that has heard nothing for `QUIET_MS` takes the lock over.
//
// Where either API is missing, each subscriber opens its own stream, which is
// exactly the old behaviour.

/** The subset of `LockManager` used here, so a verifier can supply its own. */
export interface LockManagerLike {
  request(
    name: string,
    options: { signal?: AbortSignal; steal?: boolean },
    callback: () => Promise<void>,
  ): Promise<void>
}

/** The subset of `BroadcastChannel` used here. */
export interface ChannelLike {
  postMessage(message: unknown): void
  close(): void
  onmessage: ((ev: { data: unknown }) => void) | null
}

export interface SharedStreamEnv {
  locks: LockManagerLike | null
  channel: ((name: string) => ChannelLike) | null
  /** True when the operator can see this tab. */
  visible: () => boolean
  /** Calls `cb` when visibility changes; returns the unsubscribe. */
  onVisibility: (cb: () => void) => () => void
  now: () => number
  setInterval: (cb: () => void, ms: number) => unknown
  clearInterval: (id: unknown) => void
}

/** Opens the real stream; returns the close. Same shape as the old subscribe. */
export type OpenStream<F, S> = (onFrame: (f: F) => void, onState: (s: S) => void) => () => void

/** How long a visible follower waits on a silent holder before taking over.
 *  The coordinator publishes a frame every telemetry round; ten seconds of
 *  nothing is a holder that has stopped, not a slow one. */
export const QUIET_MS = 10_000

type Message<F, S> =
  | { kind: 'frame'; frame: F }
  | { kind: 'state'; state: S }
  | { kind: 'hello' }

export function browserEnv(): SharedStreamEnv {
  const hasDoc = typeof document !== 'undefined'
  const locks =
    typeof navigator !== 'undefined' && 'locks' in navigator
      ? (navigator.locks as unknown as LockManagerLike)
      : null
  const channel =
    typeof BroadcastChannel !== 'undefined'
      ? (name: string) => new BroadcastChannel(name) as unknown as ChannelLike
      : null
  return {
    locks,
    channel,
    visible: () => !hasDoc || document.visibilityState === 'visible',
    onVisibility: (cb) => {
      if (!hasDoc) return () => {}
      document.addEventListener('visibilitychange', cb)
      return () => document.removeEventListener('visibilitychange', cb)
    },
    now: () => Date.now(),
    setInterval: (cb, ms) => setInterval(cb, ms),
    clearInterval: (id) => clearInterval(id as ReturnType<typeof setInterval>),
  }
}

/** Subscribes to the stream named `name`, sharing one `open()` across every
 *  subscriber in the browser. Returns the unsubscribe. */
export function shareStream<F, S>(
  name: string,
  open: OpenStream<F, S>,
  onFrame: (f: F) => void,
  onState: (s: S) => void,
  env: SharedStreamEnv = browserEnv(),
): () => void {
  const { locks, channel: makeChannel } = env
  if (!locks || !makeChannel) return open(onFrame, onState)

  const channel = makeChannel(name)
  let closed = false
  let leading = false
  let closeStream: (() => void) | null = null
  let releaseLock: (() => void) | null = null
  let abort = new AbortController()
  let lastHeard = env.now()
  // The holder's latest of each, replayed to a tab that says hello: a new tab
  // should not sit on "connecting" until the next frame happens to arrive.
  let lastFrame: F | undefined
  let lastState: S | undefined

  const post = (m: Message<F, S>) => {
    try {
      channel.postMessage(m)
    } catch {
      // A frame that cannot be cloned is dropped for the followers, not the holder.
    }
  }

  channel.onmessage = (ev) => {
    const m = ev.data as Message<F, S>
    if (closed || !m || typeof m !== 'object') return
    if (m.kind === 'hello') {
      if (!leading) return
      if (lastState !== undefined) post({ kind: 'state', state: lastState })
      if (lastFrame !== undefined) post({ kind: 'frame', frame: lastFrame })
      return
    }
    // A holder that lost its lock keeps listening as a follower; while it still
    // believes it leads, its own stream is the only source it trusts.
    if (leading) return
    lastHeard = env.now()
    if (m.kind === 'frame') onFrame(m.frame)
    else if (m.kind === 'state') onState(m.state)
  }

  const lead = () =>
    new Promise<void>((resolve) => {
      if (closed) return resolve()
      leading = true
      releaseLock = resolve
      closeStream = open(
        (f) => {
          lastFrame = f
          onFrame(f)
          post({ kind: 'frame', frame: f })
        },
        (s) => {
          lastState = s
          onState(s)
          post({ kind: 'state', state: s })
        },
      )
    })

  // Closes our stream and lets go of the lock (a no-op on one already stolen).
  const stepDown = () => {
    leading = false
    closeStream?.()
    closeStream = null
    const release = releaseLock
    releaseLock = null
    release?.()
    lastHeard = env.now()
  }

  // Queue for the lock; holding it means holding the stream. `steal` is the
  // take-over: the browser hands us the lock and rejects the old holder's
  // request, which then steps down and queues again behind us.
  //
  // Only the newest request's outcome counts: a take-over aborts the queued
  // request first, and that request's rejection must not queue a second one.
  let generation = 0
  const queue = (steal: boolean) => {
    const mine = ++generation
    abort = new AbortController()
    const options = steal ? { steal: true } : { signal: abort.signal }
    const settled = () => {
      if (mine !== generation) return
      stepDown()
      if (!closed) queue(false)
    }
    // Resolved: we released it. Rejected: AbortError (we unsubscribed or are
    // taking over) or the lock was stolen from us.
    locks.request(name, options, lead).then(settled, settled)
  }

  const takeOverIfSilent = () => {
    if (closed || leading || !env.visible()) return
    if (env.now() - lastHeard < QUIET_MS) return
    abort.abort()
    queue(true)
  }

  queue(false)
  post({ kind: 'hello' })
  const watchdog = env.setInterval(takeOverIfSilent, QUIET_MS / 2)
  const offVisibility = env.onVisibility(takeOverIfSilent)

  return () => {
    closed = true
    env.clearInterval(watchdog)
    offVisibility()
    abort.abort()
    stepDown()
    channel.onmessage = null
    channel.close()
  }
}
