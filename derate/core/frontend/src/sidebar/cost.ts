/** The cost section's arithmetic, with no DOM in it.
 *
 *  Same formula `CostSection` always used client-side, lifted out so a verifier
 *  can pin it: dollars per million tokens = (kW x $/kWh) / (tok/s x 3600) x 1e6.
 */

export function usdPerMtok(watts: number, tps: number, ratePerKwh: number): number | null {
  if (!(watts > 0) || !(tps > 0) || !(ratePerKwh > 0)) return null
  return (((watts / 1000) * ratePerKwh) / (tps * 3600)) * 1_000_000
}

/** Tokens per joule: tok/s over watts. Needs no rate, so it is shown even
 *  before an electricity price is set. */
export function tokensPerJoule(watts: number, tps: number): number | null {
  if (!(watts > 0) || !(tps > 0)) return null
  return tps / watts
}

/** "$0.31/M cheaper than provider-x" -- the nearest remote to compare against.
 *  `null` when there is no priced remote; never a made-up baseline. */
export function compareToRemote(
  localUsd: number | null,
  remotes: { label: string; usd: number | null }[],
): { label: string; usd: number; deltaUsd: number } | null {
  if (localUsd == null) return null
  const priced = remotes.filter((r): r is { label: string; usd: number } => r.usd != null)
  if (priced.length === 0) return null
  const nearest = priced.reduce((a, b) => (Math.abs(b.usd - localUsd) < Math.abs(a.usd - localUsd) ? b : a))
  return { label: nearest.label, usd: nearest.usd, deltaUsd: nearest.usd - localUsd }
}
