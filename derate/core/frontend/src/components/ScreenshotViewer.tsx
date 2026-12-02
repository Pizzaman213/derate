import { useEffect, useState } from 'react'
import type { AppScreenshot } from '../api/appsTypes'
import { Dialog } from './Dialog'
import { Icon } from './Icon'
import { counter, keyStep, wrapIndex } from './screenshots'

/** One screenshot: the apps wire shape, so a card hands its list straight in. */
export type Shot = AppScreenshot

/** One screenshot at full size, on `Dialog`: its caption, Previous and Next
 *  (also Left and Right), "n of m", and Escape or Close to leave. Focus goes
 *  back to whatever opened it -- the caller's job, since only it knows which
 *  thumbnail that was (`ScreenshotStrip` does it). */
export function ScreenshotViewer({
  title,
  shots,
  start,
  onClose,
}: {
  title: string
  shots: Shot[]
  start: number
  onClose(): void
}) {
  const [i, setI] = useState(() => wrapIndex(start, shots.length))
  const n = shots.length
  const shot = shots[wrapIndex(i, n)]

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const step = keyStep(e)
      if (step === 0) return
      e.preventDefault()
      setI((k) => wrapIndex(k + step, n))
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [n])

  if (!shot) return null
  return (
    <Dialog title={title} onClose={onClose} className="shotviewer">
      <figure className="shotviewer-figure">
        {/* The caption is read from the figcaption; the alt names the image only,
            so a screen reader does not say the caption twice. */}
        <img src={shot.url} alt={`${title}, screenshot ${wrapIndex(i, n) + 1}`} width={shot.width} height={shot.height} />
        {shot.caption ? <figcaption className="unit">{shot.caption}</figcaption> : null}
      </figure>
      {n > 1 ? (
        <div className="shotviewer-nav">
          <button type="button" className="ghost" aria-label="Previous screenshot" onClick={() => setI((k) => wrapIndex(k - 1, n))}>
            <Icon name="chevron-left" size={16} decorative />
          </button>
          <span className="unit" aria-live="polite">
            {counter(i, n)}
          </span>
          <button type="button" className="ghost" aria-label="Next screenshot" onClick={() => setI((k) => wrapIndex(k + 1, n))}>
            <Icon name="chevron-right" size={16} decorative />
          </button>
        </div>
      ) : null}
    </Dialog>
  )
}
