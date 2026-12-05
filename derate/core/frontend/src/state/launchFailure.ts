/** A failed launch's `last_error`, split into what derate says and the dump.
 *
 *  The deploy manager writes its own sentence(s), then a marker line, then a
 *  log: the launcher's output (`_fail_launch`) or the container's 200-line tail
 *  (`_post_mortem`). Both literals are declared once on the server, in
 *  `derate/core/backend/models/deploy/progress.py::FAILURE_DUMP_MARKS`; these
 *  are copies of them, and `launchFailure.check.mjs` pins the pair.
 *
 *  A screen that prints the whole string prints a traceback, and on the node
 *  panel that was a wall of vLLM frames above a launch log that already
 *  carries every one of them. So a screen with the log beside it shows `head`
 *  and leaves `output` to the log. Neither part is trimmed, re-cased or
 *  shortened. Pure: no React, so a `platform: 'neutral'` bundle can load it.
 */

export const LAUNCHER_OUTPUT_MARK = '\n--- launcher output ---\n'
export const BACKEND_LOG_MARK = '\n--- backend log tail ---\n'
const MARKS = [LAUNCHER_OUTPUT_MARK, BACKEND_LOG_MARK] as const

/** Split at whichever marker comes first. `output` is null when there is
 *  none; it keeps any later marker inside it, verbatim. */
export function splitLaunchFailure(text: string): { head: string; output: string | null } {
  let at = -1
  let mark = ''
  for (const m of MARKS) {
    const i = text.indexOf(m)
    if (i >= 0 && (at < 0 || i < at)) {
      at = i
      mark = m
    }
  }
  if (at < 0) return { head: text, output: null }
  return { head: text.slice(0, at), output: text.slice(at + mark.length) }
}
