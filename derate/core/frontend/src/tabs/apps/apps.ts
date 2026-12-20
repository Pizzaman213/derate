// The Apps card's decisions, pure and React-free: which state a card is in,
// which buttons are live, the sentence under the title, the lamp, and where
// Open goes. Plain module because check.mjs bundles with `platform: 'neutral'`
// and cannot import React; apps.check.mjs pins every state.
//
// Everything here reads the SERVER's answer. `job.running` is what disables
// Install, never a local "I clicked" flag: a pull takes minutes, a reload must
// show the truth, and a second press would otherwise start a second install.

import type { AppEntry, AppJobAction, AppState } from '../../api/appsTypes'
import { absTime, expiresText } from '../keys/rows'

export type CardState =
  | 'foreign' // another derate on this machine installed it; nothing here acts on it
  | 'unavailable' // this host cannot run it at all (arch, docker)
  | 'empty' // not installed, nothing in the way
  | 'refused' // not installed, and no served model can run it (start_model is null)
  | 'working' // a job is running: install, model change, password, key
  | 'running'
  | 'starting'
  | 'stopped'
  | 'failed'

export type Signal = 'live' | 'warn' | 'fault' | 'idle'

export interface Lamp {
  signal: Signal
  hollow: boolean
}

export interface Can {
  install: boolean
  open: boolean
  start: boolean
  stop: boolean
  password: boolean
  rotate: boolean
  remove: boolean
}

export interface CardView {
  state: CardState
  lamp: Lamp
  /** The short status beside the lamp: the server's `state_label`, or what a
   *  running job is doing. */
  label: string
  /** The server's sentence, when there is one; renders through Verbatim. */
  sentence: string | null
  /** Why each served model cannot run the app, "<name>: <reason>", when none
   *  can. Empty otherwise. */
  reasons: string[]
  can: Can
}

const NONE: Can = {
  install: false,
  open: false,
  start: false,
  stop: false,
  password: false,
  rotate: false,
  remove: false,
}

const WORKING: Record<AppJobAction, string> = {
  install: 'Installing…',
  model: 'Changing model…',
  password: 'Resetting password…',
  rotate: 'Renewing key…',
}

/** One lamp for an app, wherever it is drawn: the card, the Cluster tab's
 *  machine block and the node sheet. Hollow is reserved for a reading that is
 *  stale -- not installed and stopped are true, current answers and are filled.
 *  An installed app whose container is missing or dead is a fault everywhere. */
export function lampOf(state: AppState, installed: boolean, stale = false): Lamp {
  const signal: Signal =
    state === 'running'
      ? 'live'
      : state === 'restarting' || state === 'removing'
        ? 'warn'
        : installed && (state === 'absent' || state === 'dead' || state === 'unknown')
          ? 'fault'
          : 'idle'
  return { signal, hollow: stale }
}

/** The Model row. The card never picks a model: Install starts the app on
 *  the server's `start_model` (local before provider, then the longest
 *  context), and the model is changed inside the app afterwards, through the
 *  app's own key, which reaches every model /v1 serves. `tail` is muted. */
export function modelLine(e: Pick<AppEntry, 'title' | 'installed' | 'foreign' | 'start_model'>): { lead: string; tail: string } | null {
  if (e.foreign) return null
  if (e.installed) return { lead: `started on ${e.installed.model}`, tail: `; change it in ${e.title}` }
  if (e.start_model) return { lead: `starts on ${e.start_model}`, tail: `; change it in ${e.title} after install` }
  return null
}

export function viewOf(e: AppEntry, docker = true): CardView {
  const canStart = !!e.start_model
  const base = { reasons: [] as string[], lamp: lampOf(e.state, !!e.installed) }

  if (e.job?.running) {
    return {
      ...base,
      state: 'working',
      lamp: { signal: 'warn', hollow: false },
      label: WORKING[e.job.action] ?? 'Working…',
      sentence: e.job.message || e.job.step || null,
      can: NONE,
    }
  }

  // Its container is here and this derate did not make it. The server refuses
  // every action on it, so none is offered, and it is not called running: this
  // derate neither started it nor serves it.
  if (e.foreign) {
    return {
      ...base,
      state: 'foreign',
      lamp: { signal: 'idle', hollow: false },
      label: 'Not this derate’s',
      sentence: e.refusal,
      // What can go is this derate's own leftover record, never the app.
      can: { ...NONE, remove: !!e.installed },
    }
  }

  // Installed, and its definition no longer loads: the container and key are
  // real, so they can still be stopped, started and removed, and nothing that
  // would need the definition (Open, model, password, key renewal) is offered.
  if (e.orphan) {
    return {
      ...base,
      state: 'failed',
      lamp: { signal: 'fault', hollow: false },
      label: e.state_label,
      sentence: e.refusal,
      can: {
        ...NONE,
        remove: true,
        stop: e.state === 'running' || e.state === 'restarting',
        start: docker && (e.state === 'exited' || e.state === 'created' || e.state === 'paused'),
      },
    }
  }

  if (e.installed) {
    const managed = { ...NONE, remove: true, rotate: true, password: e.password_reset }
    // A job that failed after the app was installed (a key renewal, a
    // password reset) leaves the app as it was; say what failed above the state.
    const jobError = e.job?.error ?? null
    const label = e.state_label
    switch (e.state) {
      case 'running':
        return {
          ...base,
          state: 'running',
          label,
          sentence: jobError,
          can: { ...managed, open: true, stop: true },
        }
      case 'restarting':
        return { ...base, state: 'starting', label, sentence: jobError ?? e.state_detail, can: { ...managed, stop: true } }
      case 'created':
      case 'exited':
      case 'paused':
        return {
          ...base,
          state: 'stopped',
          label,
          sentence: jobError ?? e.state_detail,
          can: { ...managed, start: docker },
        }
      default:
        return {
          ...base,
          state: 'failed',
          label,
          sentence:
            jobError ??
            (e.state === 'absent'
              ? 'The container is gone. Remove clears the record and its key; install again after.'
              : e.state_detail),
          can: managed,
        }
    }
  }

  if (!e.installable || !docker) {
    return { ...base, state: 'unavailable', label: 'Cannot install here', sentence: e.refusal, can: NONE }
  }

  if (e.job?.error) {
    return {
      ...base,
      state: 'failed',
      lamp: { signal: 'fault', hollow: false },
      label: 'Install failed',
      sentence: e.job.error,
      can: { ...NONE, install: canStart },
    }
  }

  const label = e.state_label
  // Nothing served can run it: no start model, and every model's reason, or
  // the card is silent about the one thing stopping it.
  if (!canStart) {
    return {
      ...base,
      state: 'refused',
      label,
      sentence: e.models.length === 0 ? 'Nothing is served on /v1 yet. Start a model, then install.' : null,
      reasons: e.models.map((m) => `${m.name}: ${m.reason ?? 'cannot run this app.'}`),
      can: NONE,
    }
  }

  return { ...base, state: 'empty', label, sentence: null, can: { ...NONE, install: true } }
}

/** Where the browser is, as far as Open is concerned. */
export interface Here {
  hostname: string
  protocol: string
}

export interface OpenTarget {
  url: string
  /** True when the app's page is on the very host this page was loaded from
   *  over plain http: cookies are not port-isolated, so the browser would send
   *  this page's sign-in to the app's server too. */
  sharesSignIn: boolean
}

const LOOPBACK_SWAP: Record<string, string> = { localhost: '127.0.0.1', '127.0.0.1': 'localhost' }

const bracket = (host: string) => (host.includes(':') && !host.startsWith('[') ? `[${host}]` : host)

/** Where Open goes, and whether going there hands the app this page's session.
 *
 *  A browser keys cookies by host, not by host and port, so on plain http
 *  `derate_session` is sent to `http://<this host>:<app port>/` as well -- a
 *  live admin session handed to whatever the app runs. The app listens on the
 *  coordinator's own interfaces, so any other name for that machine reaches it
 *  with a cookie jar of its own: localhost and 127.0.0.1 swap, and otherwise
 *  the coordinator's other identity (its address when the page came in by
 *  name, its name when it came in by address). Only when there is no other
 *  name does Open use this host, and then `sharesSignIn` says so. */
export function openUrl(
  e: Pick<AppEntry, 'ui_port' | 'ui_path'>,
  here: Here,
  identities: (string | null | undefined)[] = [],
): OpenTarget {
  const current = here.hostname.toLowerCase().replace(/^\[|\]$/g, '')
  const candidates = [LOOPBACK_SWAP[current], ...identities]
  const other = candidates.find(
    (h): h is string => !!h && h.toLowerCase().replace(/^\[|\]$/g, '') !== current,
  )
  const host = other ?? here.hostname
  return {
    url: `http://${bracket(host)}:${e.ui_port}${e.ui_path || '/'}`,
    sharesSignIn: !other && here.protocol === 'http:',
  }
}

/** The warning under Open when it can only reach the app on this very host. */
export function sharedSignInWarning(title: string): string {
  return `On plain http your browser sends this page's sign-in to ${title} too. Open it from a different address, or put derate behind https.`
}

/** The key row's tail: when derate renews the app's key, or that it is
 *  renewing now. App keys rotate themselves (`key_rotates_at`, a few days
 *  before they expire), so the card states a renewal, never an expiry to act
 *  on; a key that is already expired, disabled or gone is "renewing". */
export function keyLine(installed: NonNullable<AppEntry['installed']>, nowSeconds: number): string {
  if (installed.key_status !== 'active') return 'renewing'
  const at = installed.key_rotates_at
  if (at !== null) return at <= nowSeconds ? 'renewing' : `renews itself on ${absTime(at)}`
  // No renewal scheduled (a key from before rotation): say when it lapses.
  return `expires ${expiresText({ expires_at: installed.key_expires_at, is_admin_key: false }, nowSeconds)}`
}

/** The server's refusal, from an ApiError or anything else thrown. The apps
 *  routes answer the gateway's ordinary envelope, `{error: {message, ...,
 *  problems?}}`: ApiError.message is already the sentence, and the problems,
 *  when there are any, follow it exactly as written. */
export function errorLines(e: unknown): string[] {
  const lines = [e instanceof Error ? e.message : String(e)]
  const body = (e as { body?: unknown } | null)?.body
  if (typeof body === 'string') {
    try {
      const problems = (JSON.parse(body) as { error?: { problems?: unknown } }).error?.problems
      if (Array.isArray(problems)) {
        for (const p of problems) if (typeof p === 'string' && !lines.includes(p)) lines.push(p)
      }
    } catch {
      // Not JSON; the message is all there is.
    }
  }
  return lines
}

// ── The catalog's filter row ───────────────────────────────────────────────

/** The categories to offer as chips: the server's order, only those some app
 *  is in, so a chip never filters to nothing. An app filed under a category
 *  the server did not list still gets a chip, after the listed ones. */
export function categoriesPresent(order: readonly string[], apps: readonly Pick<AppEntry, 'category'>[]): string[] {
  const used = new Set(apps.map((a) => a.category).filter(Boolean))
  const listed = order.filter((c) => used.has(c))
  const extra = [...used].filter((c) => !order.includes(c)).sort()
  return [...listed, ...extra]
}

/** The search box appears only once the grid is longer than one screen. */
export const SEARCH_FROM = 7

type Searchable = Pick<AppEntry, 'id' | 'title' | 'publisher' | 'blurb' | 'category' | 'tags'>

/** Apps in `category` (null = all) whose words contain every word of `query`,
 *  case-insensitively. Order is kept: the server's order is the catalog's. */
export function filterApps<T extends Searchable>(apps: readonly T[], category: string | null, query: string): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  return apps.filter((a) => {
    if (category && a.category !== category) return false
    if (words.length === 0) return true
    const hay = [a.id, a.title, a.publisher, a.blurb, a.category, ...a.tags].join(' ').toLowerCase()
    return words.every((w) => hay.includes(w))
  })
}

/** "v0.23.5" for a tested version, with the v added once; null when untested. */
export function versionPill(tested: string | null): string | null {
  if (!tested) return null
  return /^\d/.test(tested) ? `v${tested}` : tested
}
