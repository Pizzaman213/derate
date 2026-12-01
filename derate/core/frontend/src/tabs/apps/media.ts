// An app's pictures, pure: whether a picked file can be an icon or a
// screenshot, and which media calls a Save makes in which order. Split from
// definition.ts (the form <-> draft half) and pinned by definition.check.mjs.
//
// The limits are the server's: `GET /api/apps` publishes them as
// `media_limits`, and `PUT /api/apps/{id}/icon` and `/screenshots/{n}` enforce
// them (`media_refused`, `payload_too_large`). This asks the same rule in the
// browser first, so a 4 MB PNG is refused on the spot instead of after the
// definition saved; when the two ever disagree, the server is the gate.

import type { MediaLimits } from '../../api/appsTypes'

/** Move item `i` one place up (-1) or down (+1); out of range is a no-op. */
export function moveItem<T>(list: readonly T[], i: number, delta: -1 | 1): T[] {
  const j = i + delta
  if (i < 0 || i >= list.length || j < 0 || j >= list.length) return [...list]
  const out = [...list]
  ;[out[i], out[j]] = [out[j]!, out[i]!]
  return out
}

export interface PickedImage {
  name: string
  type: string
  size: number
  /** Null when the browser could not read the dimensions (an SVG with none). */
  width: number | null
  height: number | null
}

const kib = (n: number) => `${Math.round(n / 1024)} KiB`
const kinds = (types: readonly string[]) => types.map((t) => t.replace('image/', '').replace('+xml', '')).join(', ')

/** The hint under a picker: what the server takes, in its own numbers. */
export function mediaHint(kind: 'icon' | 'screenshot', l: MediaLimits): string {
  return kind === 'icon'
    ? `Square ${kinds(l.icon_types)}, ${l.icon_min_px} to ${l.icon_max_px} px a side, at most ${kib(l.icon_max_bytes)}.`
    : `${kinds(l.screenshot_types)}, ${l.screenshot_min_width} to ${l.screenshot_max_width} px wide and at most ${l.screenshot_max_height} px tall, at most ${kib(l.screenshot_max_bytes)} each.`
}

/** Why this file cannot be an app's icon or screenshot, or null. */
export function mediaProblem(kind: 'icon' | 'screenshot', f: PickedImage, l: MediaLimits): string | null {
  const types = kind === 'icon' ? l.icon_types : l.screenshot_types
  if (!types.includes(f.type)) {
    return `${f.name} is ${f.type || 'an unknown type'}; a${kind === 'icon' ? 'n icon' : ' screenshot'} must be ${kinds(types)}.`
  }
  const max = kind === 'icon' ? l.icon_max_bytes : l.screenshot_max_bytes
  if (f.size > max) return `${f.name} is ${kib(f.size)}; the limit is ${kib(max)}.`
  if (f.width === null || f.height === null) return null
  if (kind === 'icon') {
    if (f.width !== f.height) return `${f.name} is ${f.width}x${f.height}; an icon must be square.`
    if (f.width < l.icon_min_px) return `${f.name} is ${f.width}px; an icon must be at least ${l.icon_min_px}px.`
    if (f.width > l.icon_max_px) return `${f.name} is ${f.width}px; an icon must be at most ${l.icon_max_px}px.`
    return null
  }
  if (f.width < l.screenshot_min_width) {
    return `${f.name} is ${f.width}px wide; a screenshot must be at least ${l.screenshot_min_width}px.`
  }
  if (f.width > l.screenshot_max_width || f.height > l.screenshot_max_height) {
    return `${f.name} is ${f.width}x${f.height}; a screenshot must be at most ${l.screenshot_max_width}x${l.screenshot_max_height}.`
  }
  return null
}

/** The full order to PUT: every file the server lists, exactly once, in the
 *  order the form wants -- files the form does not name (a delete that has
 *  not landed yet) keep their place at the end, because the route takes the
 *  whole list or nothing. Null when it is already the server's order. */
export function orderFor(wanted: readonly string[], server: readonly string[]): string[] | null {
  const on = new Set(server)
  const seen = new Set<string>()
  const order: string[] = []
  for (const f of wanted) {
    if (on.has(f) && !seen.has(f)) {
      order.push(f)
      seen.add(f)
    }
  }
  for (const f of server) if (!seen.has(f)) order.push(f)
  return order.every((f, i) => f === server[i]) ? null : order
}
