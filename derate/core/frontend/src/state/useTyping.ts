import { useEffect, useState } from 'react'

const FIELD = 'textarea, input:not([type="checkbox"], [type="radio"], [type="range"], [type="file"], [type="button"], [type="submit"])'
/** Longer than a tap takes to become a click, and than a double tap's gap. */
const SETTLE_MS = 400

/** Whether somebody is typing into a field, for a phone, where the keyboard
 *  needs the room the bottom bar takes.
 *
 *  The answer changes only once the press that moved focus is over. A press
 *  moves focus before it clicks, so anything that shifted the page at that
 *  moment would slide the button out from under the finger: the tap on Send
 *  then lands on nothing, and the next one on whatever moved in. */
export function useTyping(): boolean {
  const [typing, setTyping] = useState(false)
  useEffect(() => {
    let timer = 0
    let pressed = false
    const settle = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        if (!pressed) setTyping(document.activeElement?.matches(FIELD) ?? false)
      }, SETTLE_MS)
    }
    const down = () => void (pressed = true)
    const up = () => {
      pressed = false
      settle()
    }
    const on: [string, () => void][] = [
      ['focusin', settle],
      ['focusout', settle],
      ['pointerdown', down],
      ['pointerup', up],
      ['pointercancel', up],
    ]
    for (const [name, fn] of on) document.addEventListener(name, fn, true)
    return () => {
      window.clearTimeout(timer)
      for (const [name, fn] of on) document.removeEventListener(name, fn, true)
    }
  }, [])
  return typing
}
