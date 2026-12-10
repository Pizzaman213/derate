import type { ParallelismRequest } from '../../api/types'

type Axis = 'tensor_parallel' | 'pipeline_parallel'

interface Props {
  /** null means "the planner picks", and sends no `parallelism`. */
  degrees: ParallelismRequest | null
  onChange: (next: ParallelismRequest | null) => void
  /** The degrees currently in force, whoever chose them. Shown as placeholder
   *  text while `degrees` is null, so an untouched field displays the planner's
   *  answer in muted type -- visibly present, visibly not yours. */
  effective: { tensor_parallel: number; pipeline_parallel: number } | null
  /** Prefix for this instance's element ids. `ModelPane` is mounted from
   *  two places -- the Models tab and the sheet -- and `AppShell` keeps every
   *  destination mounted at once, so more than one of these can be in the DOM
   *  together; with one hardcoded id, clicking "TP" in one would focus the
   *  other's field. Defaults to the Serve panel's own prefix. */
  idPrefix?: string
}

/** TP and PP, owned as a pair.
 *
 *  With `parallelism` sent as an object, an omitted key means 1, so "TP mine,
 *  PP the planner's" cannot be expressed on the wire. The whole pair is
 *  adopted on the first edit and handed back by one Reset -- the same
 *  first-touch-adopts gesture the machine picker uses.
 *
 *  There is no EP or DP field: the planner sets EP to TP for a mixture-of-
 *  experts model on one machine (models/planner/README.md, rule 4).
 *
 *  Nothing here checks legality. Head divisibility and layer counts are the
 *  planner's arithmetic; the field takes any positive integer and lets the
 *  planner say no, in its own words.
 */
export function DegreeFields({ degrees, onChange, effective, idPrefix = 'sp' }: Props) {
  const adopt = (axis: Axis, raw: string) => {
    const base: ParallelismRequest = degrees ?? {
      tensor_parallel: effective?.tensor_parallel ?? 1,
      pipeline_parallel: effective?.pipeline_parallel ?? 1,
    }
    if (raw.trim() === '') return
    const n = Number(raw)
    // Same guard the Context and Seqs fields use: a value that is not a
    // positive number is not applied, and the last good one stays.
    if (!Number.isFinite(n) || n < 1) return
    onChange({ ...base, [axis]: Math.round(n) })
  }

  const field = (axis: Axis, id: string, text: string) => (
    <div className="fld" style={{ width: 58 }}>
      <label htmlFor={id}>{text}</label>
      <input
        id={id}
        className="mono"
        type="number"
        min={1}
        value={degrees ? String(degrees[axis] ?? 1) : ''}
        placeholder={effective ? String(effective[axis]) : ''}
        onChange={(e) => adopt(axis, e.target.value)}
      />
    </div>
  )

  return (
    <>
      {field('tensor_parallel', `${idPrefix}-tp`, 'TP')}
      {field('pipeline_parallel', `${idPrefix}-pp`, 'PP')}
      {degrees ? (
        <div className="fld">
          {/* Occupies the label row so the control lines up with the fields. */}
          <label htmlFor={`${idPrefix}-degrees-reset`}>&nbsp;</label>
          <button id={`${idPrefix}-degrees-reset`} type="button" onClick={() => onChange(null)}>
            Reset
          </button>
        </div>
      ) : null}
    </>
  )
}
