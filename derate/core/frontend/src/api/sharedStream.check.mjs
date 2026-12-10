// `shareStream`: one metrics stream per browser, however many tabs subscribe.
//
// Five tabs each holding their own `/api/metrics/stream` left one of the
// browser's six HTTP/1.1 connections to the coordinator for every request of
// every tab, and the Models board and the Cluster tab drew no machines (see the
// head of `sharedStream.ts`). These are the properties that prevent it: one
// stream open at a time, every subscriber fed, the stream handed on when its
// holder goes, a silent holder taken over by a tab somebody is looking at, and
// nothing left open once everyone has gone.
//
// The lock manager and channel are fakes that keep the Web Locks and
// BroadcastChannel rules the module relies on: a lock's queue is FIFO, an
// aborted waiter is dropped, `steal` rejects the old holder's request, and a
// channel does not deliver a message to the object that posted it.
import { load, report } from '../check/harness.mjs'

const M = await load(import.meta.url, './sharedStream.ts')
const { check, done } = report()
const settle = () => new Promise((r) => setTimeout(r, 0))

function abortError() {
  const e = new Error('aborted')
  e.name = 'AbortError'
  return e
}

function fakeLocks() {
  const queues = new Map() // name -> { holder, waiting: [] }
  const q = (name) => {
    if (!queues.has(name)) queues.set(name, { holder: null, waiting: [] })
    return queues.get(name)
  }
  const grant = (name) => {
    const entry = q(name)
    if (entry.holder || !entry.waiting.length) return
    const next = entry.waiting.shift()
    entry.holder = next
    Promise.resolve()
      .then(next.cb)
      .then(
        () => {
          if (entry.holder === next) entry.holder = null
          if (!next.done) {
            next.done = true
            next.resolve()
          }
          grant(name)
        },
        () => {},
      )
  }
  return {
    request(name, options, cb) {
      return new Promise((resolve, reject) => {
        const entry = q(name)
        const me = { cb, resolve, reject, done: false }
        if (options.signal?.aborted) return reject(abortError())
        options.signal?.addEventListener('abort', () => {
          const i = entry.waiting.indexOf(me)
          if (i >= 0 && !me.done) {
            entry.waiting.splice(i, 1)
            me.done = true
            reject(abortError())
          }
        })
        if (options.steal && entry.holder) {
          const old = entry.holder
          entry.holder = null
          if (!old.done) {
            old.done = true
            old.reject(abortError())
          }
          entry.waiting.unshift(me)
        } else {
          entry.waiting.push(me)
        }
        grant(name)
      })
    },
  }
}

function fakeBus() {
  const members = new Set()
  return (name) => {
    const ch = {
      name,
      onmessage: null,
      postMessage(m) {
        const copy = JSON.parse(JSON.stringify(m))
        for (const other of members) {
          if (other !== ch && other.name === name) {
            setTimeout(() => other.onmessage?.({ data: copy }), 0)
          }
        }
      },
      close() {
        members.delete(ch)
      },
    }
    members.add(ch)
    return ch
  }
}

/** A browser: one lock manager and one bus shared by every "tab" made in it. */
function browser() {
  const locks = fakeLocks()
  const channel = fakeBus()
  const clock = { t: 1_000_000 }
  const tickers = new Set()
  const streams = { open: 0, opened: 0, emit: new Set() }
  const open = (onFrame, onState) => {
    streams.open += 1
    streams.opened += 1
    const emit = (f) => onFrame(f)
    streams.emit.add(emit)
    onState({ status: 'open' })
    return () => {
      streams.open -= 1
      streams.emit.delete(emit)
    }
  }
  const tab = ({ visible = true } = {}) => {
    const got = { frames: [], states: [] }
    const env = {
      locks,
      channel,
      visible: () => tab.visible,
      onVisibility: () => () => {},
      now: () => clock.t,
      setInterval: (cb) => {
        tickers.add(cb)
        return cb
      },
      clearInterval: (cb) => tickers.delete(cb),
    }
    const tab = { visible, got }
    tab.stop = M.shareStream('derate.metrics-stream ', open, (f) => got.frames.push(f), (s) => got.states.push(s), env)
    return tab
  }
  const broadcast = (f) => {
    for (const emit of streams.emit) emit(f)
  }
  const advance = (ms) => {
    clock.t += ms
    for (const t of [...tickers]) t()
  }
  return { tab, streams, broadcast, advance }
}

// 1. Five tabs, one stream, every tab fed.
{
  const b = browser()
  const tabs = [b.tab(), b.tab(), b.tab(), b.tab(), b.tab()]
  await settle()
  check(b.streams.open === 1, `five tabs open one stream (open=${b.streams.open})`)
  b.broadcast({ ts: 1 })
  await settle()
  check(tabs.every((t) => t.got.frames.some((f) => f.ts === 1)), 'every tab receives the frame')
  check(tabs.every((t) => t.got.states.some((s) => s.status === 'open')), 'every tab hears the stream is open')

  // 2. A tab opened later is replayed the latest frame, not left on "connecting".
  const late = b.tab()
  await settle()
  await settle()
  check(late.got.frames.some((f) => f.ts === 1), 'a late tab is replayed the last frame')
  check(b.streams.open === 1, 'the late tab opens no stream of its own')

  // 3. The holder goes: the next tab opens the stream, still only one.
  tabs[0].stop()
  await settle()
  await settle()
  check(b.streams.open === 1, `after the holder closes, exactly one stream is open (open=${b.streams.open})`)
  check(b.streams.opened === 2, `and it is a new one (opened=${b.streams.opened})`)
  b.broadcast({ ts: 2 })
  await settle()
  check(
    [...tabs.slice(1), late].every((t) => t.got.frames.some((f) => f.ts === 2)),
    'the remaining tabs keep receiving after the handover',
  )

  // 4. Everyone leaves: nothing stays open.
  for (const t of [...tabs.slice(1), late]) t.stop()
  await settle()
  await settle()
  check(b.streams.open === 0, `no stream outlives the last tab (open=${b.streams.open})`)
}

// 5. A silent holder (a frozen background tab) is taken over by a VISIBLE tab,
//    and still only one stream is open after it.
{
  const b = browser()
  const holder = b.tab({ visible: false })
  await settle()
  const looking = b.tab({ visible: true })
  const hidden = b.tab({ visible: false })
  // Let the hello and the holder's replay land before the clock moves: a
  // message delivered after the jump would (correctly) reset the quiet timer.
  await settle()
  await settle()
  await settle()
  check(b.streams.open === 1, 'one stream before the holder goes quiet')
  b.advance(M.QUIET_MS - 1)
  await settle()
  check(b.streams.opened === 1, 'a holder quiet for less than QUIET_MS is not taken over')
  b.advance(2)
  await settle()
  await settle()
  check(b.streams.opened === 2, `a visible tab takes over a holder quiet for QUIET_MS (opened=${b.streams.opened})`)
  check(b.streams.open === 1, `and the old holder closed its stream (open=${b.streams.open})`)
  b.broadcast({ ts: 3 })
  await settle()
  check(looking.got.frames.some((f) => f.ts === 3), 'the taking-over tab is fed by its own stream')
  check(
    holder.got.frames.some((f) => f.ts === 3) && hidden.got.frames.some((f) => f.ts === 3),
    'the old holder and the hidden tab are fed through the channel',
  )
  for (const t of [holder, looking, hidden]) t.stop()
  await settle()
  await settle()
  check(b.streams.open === 0, 'nothing open after all three leave')
}

// 6. A hidden tab never takes over, however long it waits.
{
  const b = browser()
  b.tab({ visible: false })
  await settle()
  b.tab({ visible: false })
  await settle()
  b.advance(M.QUIET_MS * 5)
  await settle()
  check(b.streams.opened === 1, 'hidden tabs do not take over a quiet holder')
}

// 7. Without Web Locks or BroadcastChannel it is the old behaviour: one each.
{
  let open = 0
  const env = {
    locks: null,
    channel: null,
    visible: () => true,
    onVisibility: () => () => {},
    now: () => 0,
    setInterval: () => 0,
    clearInterval: () => {},
  }
  const opener = () => {
    open += 1
    return () => (open -= 1)
  }
  const stops = [1, 2, 3].map(() => M.shareStream('x', opener, () => {}, () => {}, env))
  check(open === 3, 'with no Web Locks, each subscriber opens its own stream')
  for (const s of stops) s()
  check(open === 0, 'and closes it')
}

done()
