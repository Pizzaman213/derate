import type { UpdateStatus } from '../../api/updateTypes'

/** The Update card's decisions, kept React-free so a verifier can bundle them. */
export function channelLabel(c: UpdateStatus['channel']): string {
  return c === 'main' ? 'main (stable)' : c === 'dev' ? 'dev (latest)' : 'unknown'
}

export type UpdateState = 'unknown-channel' | 'applying' | 'available' | 'current' | 'unchecked'

export function updateState(s: UpdateStatus): UpdateState {
  if (s.channel === 'unknown') return 'unknown-channel'
  if (s.applying) return 'applying'
  if (s.update_available === true) return 'available'
  if (s.update_available === false) return 'current'
  return 'unchecked'
}

export function shortDigest(d: string): string {
  return d ? d.replace('sha256:', '').slice(0, 12) : '—'
}
