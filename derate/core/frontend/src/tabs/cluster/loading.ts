import { LAUNCH_PHASE_LABEL } from '../../state/launchPhase'
import type { DeploymentState, DownloadActivity, LaunchActivity } from '../../api/types'
import { gbytes } from '../../format'

/** A band that is not serving yet, as data.
 *
 *  Split from the drawing the way `sidebar/activity.ts` and `models/rows.ts`
 *  are, and for the same reason: which step a launch is on is a claim about
 *  the cluster, it is the part of this that can be wrong in a way types cannot
 *  catch, and `loading.check.mjs` pins every rule below.
 *
 *  **This file will not invent a step the wire cannot see.** The step is the
 *  server's `LaunchActivity.phase`, read off what the launcher and the engine
 *  print (`models/deploy/progress.py`), or a pull reporting real bytes. With
 *  neither it is "Preparing": it used to say "Downloading weights", which is
 *  false for a model already on disk. Same rule as `activity.ts`'s launch bar, which is null and always will
 *  be: no percentage exists here, so none is drawn.
 */

export type StepPhase = 'preparing' | 'downloading' | 'loading' | 'serving'

export const PHASE_ORDER: readonly StepPhase[] = [
  'preparing',
  'downloading',
  'loading',
  'serving',
]

/** The states `/api/activity` calls arriving, and the only ones that get the
 *  loading form. DEGRADED is deliberately not one: it is up and serving badly,
 *  which the band's own `degraded` word already says. STOPPING is the mirror
 *  -- it is leaving, not arriving. Kept in step with `_ARRIVING_STATES` in
 *  `gateway/internal_api.py`, which is what decides whether a launch row
 *  exists to read at all. */
export function isArriving(state: DeploymentState): boolean {
  return state === 'planned' || state === 'launching'
}

export interface LaunchStep {
  phase: StepPhase
  label: string
  /** Reached, current, or still ahead. Exactly one step is `now` until the
   *  deployment is serving, at which point every step is `done` -- a stepper
   *  with two current steps says nothing, and one with none has stalled. */
  state: 'done' | 'now' | 'todo'
  /** The right-hand column: a real size, or ''. Never a placeholder figure --
   *  a `0.0 GiB` beside a step nothing has measured reads as a measurement. */
  detail: string
}

export interface LaunchView {
  steps: LaunchStep[]
  /** Seconds since this coordinator first saw the launch, or null when there
   *  is no launch row to read one off. Null is not zero: a launch whose start
   *  nobody recorded has run for an unknown time, and `0:00` claims it started
   *  this second. `LaunchActivity.since` is honest about being the moment the
   *  coordinator noticed rather than the moment the launch began, and after a
   *  restart it is when the coordinator came back -- the caption says so. */
  elapsed: number | null
  /** Whatever the manager last recorded, verbatim. */
  error: string | null
}

/** The server's step names as this stepper's. The weights are on the GPU or on
 *  their way there from `loading` until the engine answers. */
const SERVER_PHASE: Record<string, StepPhase> = {
  preparing: 'preparing',
  downloading: 'downloading',
  loading: 'loading',
  starting: 'loading',
}

/** Which step a launch is on: the server's word, else a pull reporting bytes
 *  for it, else the one step that claims nothing. */
export function phaseOf(state: DeploymentState, pull: DownloadActivity | null, said: string | null = null): StepPhase {
  if (state === 'planned') return 'preparing'
  if (state !== 'launching') return 'serving'
  const told = said == null ? undefined : SERVER_PHASE[said]
  if (told) return told
  if (pull == null) return 'preparing'
  return pull.done ? 'loading' : 'downloading'
}

/** The pull backing this deployment, if any is running.
 *
 *  Matched against `model_id` and never `served_name`: a served name is an
 *  alias chosen here, and the puller only ever saw the model. The two spell
 *  the model the same way when the deployment came from a provider that
 *  reports its pulls, and disagree when it did not -- a miss is the ordinary
 *  case, not a fault, and it degrades to the honest default above. A finished
 *  pull still counts, because "the download finished" is the one fact that
 *  moves the stepper on. */
export function pullFor(
  downloads: readonly DownloadActivity[],
  modelId: string | null,
): DownloadActivity | null {
  if (!modelId) return null
  return downloads.find((d) => d.model === modelId && d.error == null) ?? null
}

function pullDetail(pull: DownloadActivity | null): string {
  if (pull == null || pull.total == null || pull.total <= 0) return ''
  return `${gbytes(pull.completed)} / ${gbytes(pull.total)} GiB`
}

/** The stepper, and the clock under it.
 *
 *  `now` is passed in rather than read, so this stays pure and the verifier
 *  can hold time still. */
export function launchView(
  dep: { state: DeploymentState; model_id: string },
  launch: LaunchActivity | null,
  downloads: readonly DownloadActivity[],
  now: number,
): LaunchView {
  const pull = pullFor(downloads, dep.model_id)
  const phase = phaseOf(dep.state, pull, launch?.phase)
  const at = PHASE_ORDER.indexOf(phase)
  const serving = phase === 'serving'

  const steps = PHASE_ORDER.map((p, i) => ({
    phase: p,
    // One step here, two on the server: past the load it says so, or the
    // stepper contradicts the caption beside it for a minute of every launch.
    label: p === 'loading' && phase === p && launch?.phase === 'starting' ? LAUNCH_PHASE_LABEL.starting : LAUNCH_PHASE_LABEL[p],
    state: serving || i < at ? ('done' as const) : i === at ? ('now' as const) : ('todo' as const),
    detail: p === 'downloading' ? pullDetail(pull) : '',
  }))

  return {
    steps,
    // Clamped at zero rather than allowed negative: a coordinator whose clock
    // is a second ahead of this browser's must not draw a launch that has not
    // started yet.
    elapsed: launch == null ? null : Math.max(0, Math.round(now - launch.since)),
    error: launch?.last_error ?? null,
  }
}

/** `m:ss`. Minutes are not padded and seconds always are, which is how a clock
 *  is read; `tabular-nums` in the stylesheet keeps the column from jittering
 *  as the digits change. */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.round(seconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

/** A launching row in one line: the step it is on and how long it has been,
 *  "Downloading weights · 1:42". Never a rate. */
export function launchLine(
  dep: { deployment_id: string; state: DeploymentState; model_id: string },
  activity: { launches: readonly LaunchActivity[]; downloads: readonly DownloadActivity[] } | null | undefined,
  now: number,
): string {
  const launch = activity?.launches.find((l) => l.deployment_id === dep.deployment_id) ?? null
  const view = launchView(dep, launch, activity?.downloads ?? [], now)
  const step = view.steps.find((s) => s.state === 'now')
  return `${step?.label ?? 'Launching'}${view.elapsed != null ? ` · ${clock(view.elapsed)}` : ''}`
}
