import { useEffect, useRef, useState } from 'react'
import { ScreenshotViewer, type Shot } from './ScreenshotViewer'

/** A row of 16:10 thumbnails that scrolls sideways, each a button that opens
 *  the viewer at that image. Lazy: a grid of cards does not fetch every
 *  screenshot of every app before anybody scrolls to it. When the viewer
 *  closes, focus goes back to the thumbnail that opened it. */
export function ScreenshotStrip({ title, shots }: { title: string; shots: Shot[] }) {
  const [open, setOpen] = useState<number | null>(null)
  const thumbs = useRef<(HTMLButtonElement | null)[]>([])
  const returnTo = useRef<number | null>(null)

  useEffect(() => {
    if (open === null && returnTo.current !== null) {
      thumbs.current[returnTo.current]?.focus()
      returnTo.current = null
    }
  }, [open])

  if (shots.length === 0) return null
  return (
    <>
      <ul className="shotstrip" aria-label={`${title} screenshots`}>
        {shots.map((s, i) => (
          <li key={s.url}>
            <button
              ref={(el) => {
                thumbs.current[i] = el
              }}
              type="button"
              className="shotthumb"
              title={s.caption ?? undefined}
              aria-label={s.caption ? `Open screenshot: ${s.caption}` : `Open screenshot ${i + 1} of ${shots.length}`}
              onClick={() => setOpen(i)}
            >
              <img src={s.url} alt="" loading="lazy" decoding="async" />
            </button>
          </li>
        ))}
      </ul>
      {open !== null ? (
        <ScreenshotViewer
          title={title}
          shots={shots}
          start={open}
          onClose={() => {
            returnTo.current = open
            setOpen(null)
          }}
        />
      ) : null}
    </>
  )
}
