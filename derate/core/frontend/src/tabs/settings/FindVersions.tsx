import { useEffect, useState } from 'react'
import { StackTable } from '../../components/StackTable'
import type { EngineNode, EngineRow, EngineVersion, EngineVersions } from '../../api/enginesTypes'
import { EngineMark } from '../../components/EngineMark'
import { runtimeName } from '../../state/runtime'
import { Verbatim } from '../../components/Verbatim'
import { useBackend } from '../../state/backend'
import { downloadText, machinesFor, SEARCHABLE } from './engines'

type Found = EngineVersion & { engine: string }

/** Find versions: the newest published images of each engine, read from its
 *  registry by `GET /api/engines/{engine}/versions`. "Add as release" sends
 *  only the tag; the server looks it up again and writes it as a pin_only
 *  row, so it reaches a launch only once a Pin has pulled, probed and
 *  flag-checked it. Every field a registry does not state is said so. */
export function FindVersions({
  engines, nodes, onAdded,
}: { engines: EngineRow[]; nodes: EngineNode[]; onAdded: (engine: string) => void }) {
  const { backend, invalidate } = useBackend()
  const [engine, setEngine] = useState<'all' | (typeof SEARCHABLE)[number]>('all')
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const [nightlies, setNightlies] = useState(false)
  const [answers, setAnswers] = useState<EngineVersions[] | null>(null)
  const [added, setAdded] = useState<Record<string, string>>({})
  const [refusal, setRefusal] = useState<string | null>(null)
  const [sending, setSending] = useState<string | null>(null)

  // Typing settles for a moment before the registry is asked.
  useEffect(() => {
    const t = window.setTimeout(() => setQuery(text.trim()), 400)
    return () => window.clearTimeout(t)
  }, [text])

  useEffect(() => {
    let live = true
    setAnswers(null)
    const asked = engine === 'all' ? [...SEARCHABLE] : [engine]
    Promise.all(
      asked.map((e) =>
        backend.engineVersions(e, query, nightlies).catch(
          (err: unknown): EngineVersions => ({
            engine: e, source: runtimeName(e), results: [],
            error: err instanceof Error ? err.message : String(err),
          }),
        ),
      ),
    ).then((a) => {
      if (live) setAnswers(a)
    })
    return () => {
      live = false
    }
  }, [backend, engine, query, nightlies])

  const rows: Found[] = (answers ?? []).flatMap((a) => a.results.map((v) => ({ ...v, engine: a.engine })))
  rows.sort((a, b) => (b.pushed_at ?? '').localeCompare(a.pushed_at ?? ''))

  const add = async (v: Found) => {
    setRefusal(null)
    setSending(v.image)
    try {
      const { row } = await backend.addEngineRelease(v.engine, v.tag)
      setAdded((m) => ({ ...m, [v.image]: row.id }))
      invalidate()
      onAdded(v.engine)
    } catch (e) {
      setRefusal(e instanceof Error ? e.message : String(e))
    } finally {
      setSending(null)
    }
  }

  const known = new Set(engines.map((e) => e.name))
  const choices: Array<['all' | (typeof SEARCHABLE)[number], string]> = [
    ['all', 'All'],
    ...SEARCHABLE.filter((e) => known.has(e)).map((e): [(typeof SEARCHABLE)[number], string] => [e, runtimeName(e)]),
  ]

  return (
    <>
      <h4 className="label">Find versions</h4>
      <div className="eng-find-bar">
        <input
          id="eng-find-q"
          aria-label="Search tags"
          className="mono"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Search tags, e.g. v0.35"
          spellCheck={false}
        />
        <div className="eng-find-chips" role="group" aria-label="Engine">
          {choices.map(([value, label]) => (
            <button
              key={value}
              type="button"
              className="prov-btn"
              aria-pressed={engine === value}
              onClick={() => setEngine(value)}
            >
              {label}
            </button>
          ))}
        </div>
        <label className="unit eng-find-nightly">
          <input type="checkbox" checked={nightlies} onChange={(e) => setNightlies(e.target.checked)} /> nightlies
        </label>
      </div>
      {(answers ?? []).filter((a) => a.error).map((a) => (
        <div key={a.engine} className="signin-notice">
          <Verbatim text={a.error!} size="unit" />
        </div>
      ))}
      {refusal ? <Verbatim text={refusal} size="unit" /> : null}
      {answers == null ? (
        <div className="unit" aria-busy="true" aria-live="polite">Reading the registries…</div>
      ) : rows.length === 0 ? (
        <div className="unit">No published tag matches.</div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <StackTable className="prov-models">
            <thead>
              <tr>
                <th>Version</th>
                <th>Pushed</th>
                <th style={{ textAlign: 'right' }}>Download</th>
                <th>Could run on</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((v) => {
                const fits = machinesFor(v, nodes)
                const fitsText = !v.arches
                  ? 'architecture not stated'
                  : fits.length ? fits.join(', ') : 'none of your reachable machines'
                const archText = `${(v.arches ?? ['?']).join(' + ')} · ${v.accel}`
                return (
                  <tr key={v.image}>
                    <td className="prov-fill">
                      <div className="eng-version">
                        <EngineMark engine={v.engine} small />
                        <div style={{ minWidth: 0 }}>
                          <div className="prov-clip mono">
                            {v.tag}
                            {v.kind === 'nightly' ? <span className="unit"> · nightly</span> : null}
                          </div>
                          <div className="prov-clip unit mono" title={v.image}>{v.image}</div>
                        </div>
                      </div>
                    </td>
                    <td className="mono">{v.pushed_at ? v.pushed_at.slice(0, 10) : <span className="unit">not stated</span>}</td>
                    <td className="num">{downloadText(v.size_bytes) ?? <span className="unit">not stated</span>}</td>
                    <td className="eng-fits">
                      <div className="unit">{archText}</div>
                      <div className="prov-clip" title={fitsText}>{fitsText}</div>
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      {v.in_catalog ? (
                        <span className="unit">in releases</span>
                      ) : added[v.image] ? (
                        <span className="unit" style={{ color: 'var(--live)' }}>added · pin it above</span>
                      ) : (
                        <button
                          type="button"
                          className="prov-btn"
                          disabled={sending != null}
                          aria-busy={sending === v.image}
                          onClick={() => void add(v)}
                        >
                          {sending === v.image ? 'Adding…' : 'Add as release'}
                        </button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </StackTable>
        </div>
      )}
      <div className="unit">
        Registries state the CPU architecture, not the GPU generation, so "could run on" matches only that. Pin a
        release to prove it: every machine pulls it, one per platform runs it, and its flags are checked.
      </div>
    </>
  )
}
