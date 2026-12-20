/** Text that came from the planner or the fit gate.
 *
 *  These strings are more precise than any rewrite, and they are the product:
 *  the reason a plan was chosen and the reason a launch was refused. They are
 *  rendered exactly as received — never truncated, reflowed into a summary,
 *  sentence-cased, or paraphrased. This component exists so that intent is
 *  visible at every call site.
 */
export function Verbatim({
  text,
  size = 'body',
}: {
  text: string
  /** Scale only. Every size keeps `--ink`, including `unit`: a `.unit` is
   *  muted because it is chrome, and a sentence the server wrote is content
   *  no matter how small it is set. */
  size?: 'body' | 'label' | 'unit'
}) {
  return (
    <p
      className={size === 'body' ? undefined : size}
      style={{
        margin: 0,
        fontWeight: 400,
        color: 'var(--ink)',
        // Preserve whatever whitespace the component sent, without collapsing
        // an intentional line break into a space.
        whiteSpace: 'pre-wrap',
        // An engine image's digest is one 71-character word, wider than a phone.
        overflowWrap: 'anywhere',
        // `.unit` sets line-height 1 for one-line chrome; a server sentence
        // wraps, and at 1 its lines touch. `.label`'s leading.
        lineHeight: size === 'unit' ? 1.3 : undefined,
      }}
    >
      {text}
    </p>
  )
}

/** The planner's rejected list, one line each, verbatim. */
export function VerbatimList({ items }: { items: string[] }) {
  if (items.length === 0) return null
  return (
    <ul
      style={{
        listStyle: 'none',
        margin: 0,
        padding: 0,
        display: 'grid',
        gap: 'var(--space-6)',
      }}
    >
      {items.map((line) => (
        <li
          key={line}
          className="label"
          style={{
            fontWeight: 400,
            color: 'var(--ink-muted)',
            display: 'grid',
            gridTemplateColumns: '10px 1fr',
            gap: 'var(--space-6)',
            whiteSpace: 'pre-wrap',
            overflowWrap: 'anywhere',
          }}
        >
          <span aria-hidden className="mono">
            {'×'}
          </span>
          <span>{line}</span>
        </li>
      ))}
    </ul>
  )
}
