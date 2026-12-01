import type { AppValidation } from '../../api/appsTypes'
import { IssueList } from '../../components/IssueList'

/** What the server said about a definition: problems as errors (it will not
 *  load), notes as warnings (it loads, and something is worth knowing). */
export function ValidationResult({ result }: { result: AppValidation }) {
  return (
    <div role={result.ok ? 'status' : 'alert'}>
      <div className="label">{result.ok ? 'This definition loads.' : 'This definition does not load yet:'}</div>
      <IssueList
        label="What the coordinator found"
        empty="Nothing to fix."
        issues={[
          ...result.problems.map((message, i) => ({ id: `p${i}`, level: 'error' as const, message })),
          ...result.notes.map((message, i) => ({ id: `n${i}`, level: 'warn' as const, message })),
        ]}
      />
    </div>
  )
}
