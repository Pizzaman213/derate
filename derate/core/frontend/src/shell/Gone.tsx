/** An id the sheet cannot find. `text` replaces the generic sentence where
 *  the caller can say more (an app: "<title> is no longer installed."). */
export function Gone({ id, onClose, text = 'No longer in the cluster.' }: { id: string; onClose: () => void; text?: string }) {
  // data-gone: how a test tells this screen apart without its text, which
  // the caller may replace (check/uitask.mjs).
  return (
    <div data-gone="">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
        <span className="label mono">{id}</span>
        <button type="button" onClick={onClose}>Close</button>
      </div>
      <p className="unit" style={{ marginTop: 'var(--space-8)' }}>
        {text}
      </p>
    </div>
  )
}
