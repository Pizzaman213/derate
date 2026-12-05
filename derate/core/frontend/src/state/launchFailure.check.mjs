// How a failed launch's `last_error` is split for a screen. Hermetic --
// launchFailure.ts is pure, and the server's literals are read off the
// checkout, not off a running coordinator.
//
//   node src/state/launchFailure.check.mjs
//
// The bug this exists for: the node panel printed `last_error` whole, and
// since `_post_mortem` appends the container's 200-line log tail to it, a
// failed vLLM launch drew a wall of traceback frames above the launch log that
// already holds every one of them. The panel shows the head now; the split
// only works while these literals agree with the ones manager.py writes.

import { readFileSync } from 'node:fs'
import { load, report } from '../check/harness.mjs'

const F = await load(import.meta.url, './launchFailure.ts')
const { check, done } = report()

// The two markers are the server's, character for character.
const progress = readFileSync(
  new URL('../../../backend/models/deploy/progress.py', import.meta.url),
  'utf8',
)
const py = (name) => {
  const m = progress.match(new RegExp(`^${name} = "(.*)"$`, 'm'))
  return m ? m[1].replaceAll('\\n', '\n') : null
}
check(py('LAUNCHER_OUTPUT_MARK') === F.LAUNCHER_OUTPUT_MARK, 'launcher mark matches progress.py')
check(py('BACKEND_LOG_MARK') === F.BACKEND_LOG_MARK, 'backend log mark matches progress.py')

const why = 'backend did not answer within 1800s: EngineCore failed to start.'
const tail = '(APIServer pid=93) RuntimeError: Engine core initialization failed.'

// The case the node panel hit: no launcher output, a post-mortem tail.
const postMortem = F.splitLaunchFailure(`${why}${F.BACKEND_LOG_MARK}${tail}`)
check(postMortem.head === why, 'a post-mortem tail is not part of the head')
check(postMortem.output === tail, 'the tail is the output, verbatim')

// Both dumps: split at the FIRST, and the second stays inside the output.
const both = F.splitLaunchFailure(`${why}${F.LAUNCHER_OUTPUT_MARK}the agent said${F.BACKEND_LOG_MARK}${tail}`)
check(both.head === why, 'two dumps: the head ends at the first marker')
check(both.output === `the agent said${F.BACKEND_LOG_MARK}${tail}`, 'two dumps: the second marker is kept in the output')

// The order the markers are listed in is not the order they are found in.
const reversed = F.splitLaunchFailure(`${why}${F.BACKEND_LOG_MARK}a${F.LAUNCHER_OUTPUT_MARK}b`)
check(reversed.head === why, 'whichever marker comes first in the text wins')

// No dump: the whole text is the head. A refusal is never cut.
const refusal = 'Will not fit: 3.2 GiB over budget.'
const plain = F.splitLaunchFailure(refusal)
check(plain.head === refusal && plain.output === null, 'no marker: the whole text is the head')

// A tail with no sentence before it: an empty head, which the panel skips.
const bare = F.splitLaunchFailure(`${F.BACKEND_LOG_MARK}${tail}`)
check(bare.head === '' && bare.output === tail, 'nothing before the marker: an empty head')

done()
