import { usePhone } from '../state/usePhone'
import { Verbatim } from './Verbatim'

/** A fact a desktop shows on hover, in words under its control on a phone,
 *  where nothing hovers. Goes beside the `title` it repeats; the text is the
 *  same string, whole, and draws nothing on a wider screen. `verbatim` is for a
 *  sentence the planner or the fit gate wrote. */
export function PhoneNote({ text, verbatim }: { text?: string | null | false; verbatim?: boolean }) {
  if (!usePhone() || !text) return null
  return <span className="unit phonenote">{verbatim ? <Verbatim text={text} size="unit" /> : text}</span>
}
