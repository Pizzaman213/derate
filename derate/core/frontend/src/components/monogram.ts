/** A coloured tile with two letters: the mark drawn for something that has no
 *  picture of its own yet -- a model publisher on the Models screen
 *  (`tabs/models/OwnerMark`), an app without an icon (`AppIcon`).
 *
 *  Pure and React-free: `owner.ts` re-exports these under its own names, and
 *  `rows.check.mjs` bundles that file with `platform: 'neutral'`.
 *
 *  The palette is decorative, confined to identity marks, and deliberately
 *  excludes the three signal hues: an accent that landed on signal green would
 *  read as a verdict. The values are `color.avatar.*` in the design pack,
 *  theme-invariant. */
const PALETTE = Array.from({ length: 10 }, (_, i) => `var(--avatar-${i + 1})`)

function hashString(value: string): number {
  let h = 0
  for (let i = 0; i < value.length; i++) h = (h * 31 + value.charCodeAt(i)) | 0
  return Math.abs(h)
}

/** The same name is the same colour everywhere and across reloads. */
export function monogramAccent(name: string): string {
  const key = name.trim() || '?'
  return PALETTE[hashString(key) % PALETTE.length]!
}

/** Two letters: the first of each of the first two words, else the first two. */
export function monogramInitials(name: string): string {
  const cleaned = name.replace(/[^A-Za-z0-9]+/g, ' ').trim()
  if (!cleaned) return '?'
  const words = cleaned.split(/\s+/)
  if (words.length > 1) return (words[0]![0]! + words[1]![0]!).toUpperCase()
  return cleaned.slice(0, 2).toUpperCase()
}
