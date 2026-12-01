import { useEffect, useId, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { containTab } from './focusTrap'
import { Icon } from './Icon'

/** A modal that closing loses nothing in: a portal over the Sheet's scrim, a
 *  titled head with Close, focus moved in on open and kept inside, and Escape
 *  as a second way out unless `escape` is false.
 *
 *  RevealModal is deliberately NOT one of these: it has no Close and ignores
 *  Escape, because a reveal dismissed by a stray key is a secret nobody wrote
 *  down. Everything else that wants a dialog -- adding a provider, adding an
 *  app -- is this. */
export function Dialog({
  title,
  onClose,
  escape = true,
  className,
  children,
}: {
  title: string
  onClose(): void
  escape?: boolean
  /** Extra classes on the card, beside `card wide`. */
  className?: string
  children: ReactNode
}) {
  const cardRef = useRef<HTMLDivElement>(null)
  const titleId = useId()
  // Read through refs so a re-render -- a poll landing, a parent passing a new
  // `onClose` closure -- never re-runs the effect below. It used to, and every
  // re-run moved focus back to the card: the viewer's buttons and the edit
  // form's inputs lost focus every few seconds.
  const close = useRef(onClose)
  const escapes = useRef(escape)
  close.current = onClose
  escapes.current = escape

  useEffect(() => {
    const card = cardRef.current
    // Once, on open: focus is the user's from here on.
    card?.focus()
    const onKeyDown = (e: KeyboardEvent) => {
      if (escapes.current && e.key === 'Escape') close.current()
      else containTab(e, card)
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [])

  return createPortal(
    <div className="sheet on" role="presentation">
      <div
        ref={cardRef}
        className={`card wide dialog${className ? ` ${className}` : ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
      >
        <div className="dialog-head">
          <h2 id={titleId}>{title}</h2>
          <button type="button" className="ghost" aria-label="Close" onClick={onClose}>
            <Icon name="close" size={16} decorative />
          </button>
        </div>
        {children}
      </div>
    </div>,
    document.body,
  )
}
