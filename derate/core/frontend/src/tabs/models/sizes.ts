// How long a conversation may be and how many run at once, in words.
//
// Pure, so `sizes.check.mjs` pins every sentence. No size is worked out here:
// the choices, their memory and the reason for the default all come from
// `/api/plan` (`backend/models/fit/sizing.py`).

import type { FitResult, LaunchRequest } from '../../api/types'
import type { SizeChoice } from '../../api/sizeTypes'

/** A box's name and what it is for, from the numbers beside it: the same choice
 *  is longer than Balanced on one model and only smaller on the next. Choices
 *  that came out the same as Balanced are Balanced. */
export function boxOf(c: SizeChoice, sizes: SizeChoice[]): { title: string; about: string } {
  const usual = balancedOf(sizes)
  if (c === usual) return { title: 'Balanced', about: 'What derate picks by itself.' }
  if (c.names.includes('longest')) {
    return !usual || c.context > usual.context
      ? { title: 'Longest', about: 'One at a time, as long as it can be.' }
      : { title: 'Smallest', about: 'One at a time, in less memory.' }
  }
  if (c.names.includes('more')) {
    return { title: 'More requests', about: usual && c.context < usual.context ? 'More at a time, each one shorter.' : 'More at a time, in more memory.' }
  }
  return { title: c.names.join(', '), about: '' }
}

export const balancedOf = (sizes: SizeChoice[]): SizeChoice | null => sizes.find((c) => c.names.includes('balanced')) ?? null

export const requestsAtOnce = (n: number) => `${n.toLocaleString()} ${n === 1 ? 'request' : 'requests'} at once`

export const tokensEach = (n: number) => `${n.toLocaleString()} tokens per conversation`

/** What a memory figure is measured against, in the words the page uses. */
export const ofWhat = (live: boolean) => (live ? 'free now' : 'this machine can give')

/** A token count as reading matter: about three English words to four tokens. */
export function inWords(tokens: number): string {
  const words = tokens * 0.75
  const step = words >= 10_000 ? 1000 : words >= 1000 ? 100 : words >= 100 ? 10 : 1
  const near = Math.max(1, Math.round(words / step) * step)
  return `${tokens.toLocaleString()} tokens is roughly ${near.toLocaleString()} English words, prompt and answer together.`
}

/** The choice these numbers are, or null when they are nobody's choice. */
export function choiceOf(sizes: SizeChoice[], context: number, concurrency: number): SizeChoice | null {
  return sizes.find((c) => c.context === context && c.concurrency === concurrency) ?? null
}

/** Whose numbers these are. `loaded` is the saved or last-run request the page
 *  opened with: its numbers are not a choice anybody made on this screen. */
export type SizeOwner = 'planner' | 'you' | 'last-run' | 'saved'

/** Where the request the page opened with came from. */
export type LoadedFrom = 'loaded' | 'default' | 'last-run' | null

export function sizeOwnerOf(
  named: { context: number | null; concurrency: number | null },
  loaded: Pick<LaunchRequest, 'context' | 'concurrency'> | null,
  source: LoadedFrom,
): SizeOwner {
  if (named.context == null && named.concurrency == null) return 'planner'
  if (loaded && loaded.context === named.context && loaded.concurrency === named.concurrency) {
    return source === 'last-run' ? 'last-run' : 'saved'
  }
  return 'you'
}

/** What the session adds about the size on screen. */
export interface SizeFacts {
  /** Whose the length and the request count are, and whose the machines. */
  sizeOwner: SizeOwner
  nodesOwner: SizeOwner
  /** The last Serve was refused because free memory had moved: nothing was
   *  launched, and the verdict on screen is the one taken since. */
  resized: boolean
  /** Whether the machines' disks have been read at all. */
  cacheKnown: boolean
}

/** Whose machines these are: a loaded setup's are not a pick made on this screen. */
export function machinesOwner(picked: string[] | null, loaded: string[] | null | undefined, source: LoadedFrom): SizeOwner {
  if (picked == null) return 'planner'
  if (source == null || loaded?.join() !== picked.join()) return 'you'
  return source === 'last-run' ? 'last-run' : 'saved'
}

export const OWNER_SAYS: Record<SizeOwner, string> = {
  planner: 'chosen for you',
  you: 'you set this',
  'last-run': 'from your last run',
  saved: 'from your saved setup',
}

/** One rank's memory as the model and a slice per request, from the gate's own
 *  terms. Null where the cache is nothing to divide (a refusal charges none). */
export function slices(fit: FitResult | null, concurrency: number): { model: number; each: number; count: number; drawn: boolean } | null {
  if (!fit || fit.breakdown.kv_cache <= 0 || concurrency < 1) return null
  const each = fit.breakdown.kv_cache / concurrency
  // Thinner than this and a slice is all divider: one block says as much.
  const drawn = each / Math.max(fit.breakdown.total, fit.usable_per_node) >= 0.006
  return { model: fit.breakdown.total - fit.breakdown.kv_cache, each, count: concurrency, drawn }
}
