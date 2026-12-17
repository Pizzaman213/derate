/** Two thirds of a finger's target: a second tap lands within this of the first. */
const NEAR_PX = 30

/** Swallows presses on one spot for a moment after a phone's bottom pick list
 *  closes there.
 *
 *  The list covers other controls, so the tap that closes it -- on a choice, or
 *  outside it -- ends with the finger over one of them. Without this the same
 *  tap, or the second half of a double tap, presses what was underneath: a
 *  model's Serve button, or the Close of the form being filled in. A native
 *  picker takes that tap too. A press anywhere else is meant, so it goes
 *  through, as does a keyboard click (`detail` 0). `at` is the event that closed
 *  it: a press still held down counts from its end, however long that is. */
export function holdTaps(at: { type: string; clientX: number; clientY: number }, ms = 500): void {
  const swallow = (e: MouseEvent) => {
    if (e.detail === 0 || Math.hypot(e.clientX - at.clientX, e.clientY - at.clientY) > NEAR_PX) return
    e.preventDefault()
    e.stopImmediatePropagation()
  }
  const names = ['mousedown', 'mouseup', 'click', 'dblclick'] as const
  for (const n of names) window.addEventListener(n, swallow, true)
  const ends = ['pointerup', 'pointercancel'] as const
  const release = () => {
    for (const n of ends) window.removeEventListener(n, release, true)
    window.setTimeout(() => {
      for (const n of names) window.removeEventListener(n, swallow, true)
    }, ms)
  }
  if (at.type === 'pointerdown') for (const n of ends) window.addEventListener(n, release, true)
  else release()
}
