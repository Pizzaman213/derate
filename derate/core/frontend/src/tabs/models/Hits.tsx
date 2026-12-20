import { Fragment } from 'react'

/** The text with each matched word marked, so a row or a suggestion shows WHY
 *  it matched rather than asking you to find the words yourself. */
export function Hits({ text, hits }: { text: string; hits: [number, number][] }) {
  let at = 0
  return (
    <>
      {hits.map(([a, b]) => {
        const before = text.slice(at, a)
        at = b
        return (
          <Fragment key={a}>
            {before}
            <mark>{text.slice(a, b)}</mark>
          </Fragment>
        )
      })}
      {text.slice(at)}
    </>
  )
}
