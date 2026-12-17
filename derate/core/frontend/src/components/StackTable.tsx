import { useLayoutEffect, useRef, type ComponentPropsWithoutRef } from 'react'

/** Explicit roles, because `display: block` on a phone drops the implicit ones
 *  and a screen reader would stop calling it a table. */
const ROLES: Record<string, string> = { TABLE: 'table', THEAD: 'rowgroup', TBODY: 'rowgroup', TFOOT: 'rowgroup', TR: 'row', TH: 'columnheader', TD: 'cell' }

function label(table: HTMLTableElement) {
  const heads = [...(table.tHead?.rows[0]?.cells ?? [])].map((th) => th.textContent?.trim() ?? '')
  for (const el of [table, ...table.querySelectorAll<HTMLElement>('thead, tbody, tfoot, tr, th, td')]) {
    if (!el.hasAttribute('role')) el.setAttribute('role', ROLES[el.tagName] ?? '')
  }
  for (const body of table.tBodies) {
    for (const row of body.rows) {
      let column = 0
      for (const cell of row.cells) {
        // A cell across several columns answers to none of them by name.
        const text = cell.colSpan > 1 ? '' : (heads[column] ?? '')
        if (cell.dataset.label !== text) cell.dataset.label = text
        column += cell.colSpan
      }
    }
  }
}

/** A list of things as a table, and on a phone as a block per row: the first
 *  cell is the block's title, every other cell a line with its column's name
 *  (`table.stack` in styles/phone.css). No column is dropped.
 *
 *  Each cell's name is copied from the header rather than typed beside it, so
 *  the two cannot disagree; an observer keeps that true for rows a child adds
 *  without this component rendering again. For comparing figures down a column,
 *  use a `.pintable` instead: it scrolls with its first column fixed. */
export function StackTable({ className, ...rest }: ComponentPropsWithoutRef<'table'>) {
  const ref = useRef<HTMLTableElement>(null)
  useLayoutEffect(() => {
    const table = ref.current
    if (!table) return
    label(table)
    const seen = new MutationObserver(() => label(table))
    seen.observe(table, { childList: true, subtree: true, characterData: true })
    return () => seen.disconnect()
  }, [])
  return <table {...rest} ref={ref} className={className ? `stack ${className}` : 'stack'} />
}
