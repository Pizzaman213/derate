import { useEffect, useState } from 'react'
import { monogramAccent, monogramInitials } from './monogram'

/** An app's mark: its own icon when it has one, else the same coloured
 *  two-letter tile a publisher without an avatar gets on the Models screen
 *  (components/monogram.ts). 40 on a card, 20 in a row -- the Cluster tab's
 *  machine block and the node sheet.
 *
 *  Decorative: the app's name is always written beside it, so the image has
 *  an empty alt and the tile is hidden from assistive tech. An icon that
 *  fails to load falls back to the tile rather than a broken-image glyph. */
export function AppIcon({ name, src, size }: { name: string; src: string | null; size: 20 | 40 }) {
  const [failed, setFailed] = useState(false)
  useEffect(() => setFailed(false), [src])
  const drawn = src && !failed
  return (
    <span
      className={`appicon appicon-${size}`}
      style={drawn ? undefined : { background: monogramAccent(name) }}
      aria-hidden="true"
    >
      {drawn ? (
        <img src={src} alt="" width={size} height={size} loading="lazy" decoding="async" onError={() => setFailed(true)} />
      ) : (
        <span className="appicon-initials">{monogramInitials(name)}</span>
      )}
    </span>
  )
}
