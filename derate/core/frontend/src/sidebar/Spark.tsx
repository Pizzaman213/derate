import { useState } from 'react'
import { ChartCell } from '../tabs/dashboard/Chart'
import type { TelemetryPoint } from '../state/useTelemetry'
import { pointAt, type Pt } from './scrub'

/** A sparkline you can scrub. Reports the fraction along the series' own time
 *  span under the pointer so the card can show THAT moment's value instead of
 *  the latest one, and draws a rule at it. `ChartCell` stays the drawing. */
export function Spark({
  points,
  label,
  onScrub,
  height,
}: {
  points: TelemetryPoint[]
  label: string
  onScrub: (p: Pt | null) => void
  height?: number
}) {
  const [frac, setFrac] = useState<number | null>(null)
  return (
    <div
      style={{ position: 'relative', minWidth: 0 }}
      onPointerMove={(e) => {
        const r = e.currentTarget.getBoundingClientRect()
        const f = r.width > 0 ? (e.clientX - r.left) / r.width : 0
        setFrac(f)
        onScrub(pointAt(points, f))
      }}
      onPointerLeave={() => {
        setFrac(null)
        onScrub(null)
      }}
    >
      <ChartCell points={points} label={label} height={height} />
      {frac != null ? (
        <div
          aria-hidden
          style={{
            position: 'absolute',
            top: 0,
            bottom: 0,
            left: `${Math.min(1, Math.max(0, frac)) * 100}%`,
            width: 1,
            background: 'var(--ink-muted)',
          }}
        />
      ) : null}
    </div>
  )
}
