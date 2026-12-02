import { useEffect, useState } from 'react'
import type { AppAbout as About } from '../../api/appsTypes'
import { Icon } from '../../components/Icon'
import { Markdown } from '../../components/Markdown'
import { VerbatimList } from '../../components/Verbatim'
import { useBackend } from '../../state/backend'
import { errorLines } from './apps'

/** What the app is, from its own README, and what changed in the version this
 *  entry was tested with. Fetched once, the first time About opens -- a grid
 *  of cards does not read every README up front. Rendered by the same safe
 *  renderer Chat uses: React elements only, http(s) links only, images and
 *  raw HTML stay text. */
export function AppAbout({ id, version }: { id: string; version: string | null }) {
  const { backend } = useBackend()
  const [about, setAbout] = useState<About | null>(null)
  const [error, setError] = useState<string[]>([])

  useEffect(() => {
    let live = true
    backend
      .appAbout(id)
      .then((a) => live && setAbout(a))
      .catch((e) => live && setError(errorLines(e)))
    return () => {
      live = false
    }
  }, [backend, id])

  if (error.length) return <VerbatimList items={error} />
  if (!about) {
    return (
      <div className="unit" aria-busy="true">
        Reading…
      </div>
    )
  }
  return (
    <div className="appabout">
      {about.changelog ? (
        <section>
          <h4>{version ? `What's new in ${version}` : "What's new"}</h4>
          <Markdown text={about.changelog} />
        </section>
      ) : null}
      {about.readme ? <Markdown text={about.readme} /> : null}
      {!about.readme && !about.changelog ? <div className="unit">This app ships no README.</div> : null}
    </div>
  )
}

/** The container's last lines, fetched only while the disclosure is open and
 *  refreshed on request: a log tail is a look, not a stream. Drawn in the
 *  same `.logbox` frame as a deployment's backend log. */
export function AppLogs({ id }: { id: string }) {
  const { backend } = useBackend()
  const [lines, setLines] = useState<string[] | null>(null)
  const [error, setError] = useState<string[]>([])
  const [round, setRound] = useState(0)
  const [pending, setPending] = useState(false)

  useEffect(() => {
    let live = true
    setPending(true)
    backend
      .appLogs(id, 50)
      .then((r) => {
        if (!live) return
        setLines(r.lines)
        setError([])
      })
      .catch((e) => live && setError(errorLines(e)))
      .finally(() => live && setPending(false))
    return () => {
      live = false
    }
  }, [backend, id, round])

  return (
    <div className="logbox">
      <h4>
        <span>
          container log
          {lines ? <span className="unit"> · {lines.length} lines</span> : null}
        </span>
        <button type="button" onClick={() => setRound((n) => n + 1)} disabled={pending}>
          <Icon name="refresh" size={12} decorative /> {pending ? 'Reading…' : 'Refresh'}
        </button>
      </h4>
      {error.length ? <VerbatimList items={error} /> : null}
      {lines !== null && lines.length > 0 ? <pre className="mono body">{lines.join('\n')}</pre> : null}
      {lines !== null && lines.length === 0 ? <div className="unit">The container has written nothing yet.</div> : null}
    </div>
  )
}
