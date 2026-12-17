import { describe, expect, it } from 'vitest'
import { chart } from '../../index'
import { host } from '../host'

const rows = [1, 2, 4, 8].flatMap((x) => [
  { x, series: 'ceiling', y: 100 / x },
  { x, series: 'measured', y: 80 / x },
])

describe('multi-line options', () => {
  it('draws vertical markers and dashed series', () => {
    const el = host()
    const h = chart('multi-line', el, rows, { xType: 'number', animate: false, dashed: ['ceiling'], verticalMarkers: [{ x: 4, series: 'ceiling', label: 'KV full' }] })
    const svg = h.exportSVG()
    expect(svg).toContain('KV full')
    expect((svg.match(/stroke-dasharray/g) ?? []).length).toBeGreaterThanOrEqual(2)
    h.destroy?.()
  })
  it('gives a joined marker label a row each when it fits on neither side of its rule', () => {
    const parts = ['bf16: KV full at 4', 'ceiling: KV full at 4', 'a rather longer name: KV full at 4', 'your setting: 4', 'and one more name: KV full at 4', 'the last of the names: KV full at 4']
    const texts = (label: string) => {
      const el = host()
      const h = chart('multi-line', el, rows, { xType: 'number', animate: false, verticalMarkers: [{ x: 4, series: 'ceiling', label }] })
      const found = Array.from(el.querySelectorAll('text')).map((t) => t.textContent)
      h.destroy?.()
      return found
    }
    const split = texts(parts.join(' · '))
    for (const part of parts) expect(split).toContain(part)
    expect(texts('your setting: 4 · KV full')).toContain('your setting: 4 · KV full')
  })
  it('draws pointsOnly series as dots with no line', () => {
    const el = host()
    const h = chart('multi-line', el, rows, { xType: 'number', animate: false, pointsOnly: ['measured'] })
    expect(el.querySelectorAll('path').length).toBeGreaterThan(0)
    const svg = h.exportSVG()
    expect(svg).not.toMatch(/stroke-dasharray/)
    // one line path for 'ceiling' only
    const lines = Array.from(el.querySelectorAll('path')).filter((p) => (p.getAttribute('d') ?? '').startsWith('M') && p.getAttribute('fill') === 'none')
    expect(lines.length).toBeLessThanOrEqual(1)
    h.destroy?.()
  })
  it('defaults keep earlier output', () => {
    const h = chart('multi-line', host(), rows, { xType: 'number', animate: false })
    expect(h.exportSVG()).not.toMatch(/stroke-dasharray/)
  })
})
