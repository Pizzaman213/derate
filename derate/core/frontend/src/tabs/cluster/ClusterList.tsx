import { useEffect, useRef, type ReactNode } from 'react'
import { TapRow, TapRowBody } from '../../components/TapRow'
import { Verbatim } from '../../components/Verbatim'
import { fmtUnit, gbytes } from '../../format'
import { useMetrics } from '../../state/metrics'
import { useActivity, useApps } from '../../state/resources'
import { useSelection } from '../../state/selection'
import { lampOf, viewOf } from '../apps/apps'
import { usageLine } from './clients'
import { machineSignal, modelCount, modelLine, modelSignal, providerTargets, splitState, targetCount, targetLine, targetsSignal } from './clusterList'
import { balancerTargets, targetSplit, type Block, type Doc, type ServerSnapshot } from './doc'
import { isArriving, launchLine } from './loading'

type Of<K extends Block['kind']> = Extract<Block, { kind: K }>

/** The cluster as a list, for a phone: the canvas's own blocks (doc.ts), read
 *  top to bottom. Machines, models and apps open their sheet; a route or a
 *  provider opens in place. Nothing here edits the wiring. */
export function ClusterList({
  blocks,
  doc,
  snapshot,
  open,
}: {
  blocks: readonly Block[]
  doc: Doc
  snapshot: ServerSnapshot
  /** A block to open and bring into view: the one tapped on the canvas. */
  open: string | null
}) {
  const { openSheet } = useSelection()
  const { frame } = useMetrics()
  const activity = useActivity()
  // The Apps screen's own verdict on each: the topology says a container runs,
  // not that its definition no longer loads or a job on it failed.
  const apps = useApps()
  const of = <K extends Block['kind']>(kind: K) => blocks.filter((b): b is Of<K> => b.kind === kind)
  const now = Date.now() / 1000
  const rate = (tps: number | null | undefined) => (tps != null ? fmtUnit(tps, 1, 'tok/s') : undefined)

  return (
    <div className="clusterlist">
      <Group title="Machines" empty="No machine has joined.">
        {of('machine').flatMap((b) => [
          <TapRow
            key={b.id}
            signal={machineSignal(b)}
            title={b.title}
            sub={[
              b.rows.length === 0 ? 'no models running here' : modelCount(b.rows.length),
              b.memory.total != null && b.memory.used != null
                ? `${gbytes(b.memory.used, 1)} of ${gbytes(b.memory.total, 1)} GiB used`
                : null,
            ]
              .filter(Boolean)
              .join(' · ')}
            onClick={() => openSheet({ kind: 'node', id: b.node_id })}
          />,
          ...b.rows.map((r) => (
            <TapRow
              key={r.id}
              signal={modelSignal(r)}
              title={<span className="mono">{r.title}</span>}
              sub={[modelLine(r), !r.rank && isArriving(r.state) ? launchLine(r, activity.data, now) : null].filter(Boolean).join(' · ') || null}
              value={
                r.rank || isArriving(r.state)
                  ? undefined
                  : rate(frame?.deployments?.find((d) => d.deployment_id === r.deployment_id)?.tokens_per_sec)
              }
              onClick={() => openSheet({ kind: 'dep', id: r.served })}
            />
          )),
        ])}
      </Group>

      <Group title="Routes" empty="No model is served yet.">
        {of('split').map((b) => {
          const targets = balancerTargets(doc, snapshot, b.served)
          const { split } = targetSplit(doc, b.served, targets)
          const routing = snapshot.routing.find((r) => r.served_name === b.served)
          const limits = [b.limits.rpm ? `${b.limits.rpm} requests a minute` : null, b.limits.tpm ? `${b.limits.tpm} tokens a minute` : null]
          return (
            <InPlace
              key={b.id}
              open={open === b.id}
              summary={
                <TapRowBody
                  signal={targetsSignal(b.served, b.targets)}
                  title={<span className="mono">{b.served}</span>}
                  sub={splitState(b) ?? targetCount(targets)}
                  chevron="chevron-down"
                />
              }
            >
              <p className="unit">
                Policy: {b.policy === 'auto' ? `auto${routing ? ` (${routing.policy})` : ', the router picks'}` : b.policy}
              </p>
              {b.policy === 'auto' && routing?.auto_reason ? <Verbatim text={routing.auto_reason} size="unit" /> : null}
              <p className="unit">Limit: {limits.filter(Boolean).join(', ') || 'none'}</p>
              {targets.map((t) => (
                <p key={t.id}>
                  <span className="label mono">{t.label}</span>
                  <span className="unit">{targetLine(t, split[t.id])}</span>
                </p>
              ))}
            </InPlace>
          )
        })}
      </Group>

      <Group title="Providers" empty="No provider is set up.">
        {of('provider').map((b) => (
          <InPlace
            key={b.id}
            open={open === b.id}
            summary={
              <TapRowBody
                signal={targetsSignal(b.title, b.enabled ? providerTargets(b.rows, snapshot.routing) : [])}
                title={b.title}
                sub={`${b.enabled ? 'enabled' : 'switched off'} · ${modelCount(b.rows.length)} on the API`}
                chevron="chevron-down"
              />
            }
          >
            <p className="unit">Priority {b.priority}</p>
            {b.rows.map((r) => (
              <p key={r.id}>
                <span className="label mono">{r.title}</span>
                <span className="unit">
                  {[r.sub, rate(frame?.remotes?.find((x) => x.target_id === r.target_id)?.tokens_per_sec)].filter(Boolean).join(' · ')}
                </span>
              </p>
            ))}
          </InPlace>
        ))}
      </Group>

      <Group title="Apps" empty="No app is installed.">
        {of('app').map(({ id, app }) => {
          const entry = apps.data?.apps.find((a) => a.id === app.id)
          const seen = entry ? viewOf(entry) : { lamp: lampOf(app.state, true), label: app.state_label, sentence: null }
          return (
            <TapRow
              key={id}
              signal={{ value: seen.lamp.signal, label: `${app.title}: ${seen.label}` }}
              title={app.title}
              // Why its light is not green comes first.
              sub={seen.sentence ?? `${app.model ? `uses ${app.model}` : seen.label} · ${usageLine(app.usage)}`}
              onClick={() => openSheet({ kind: 'app', id: app.id })}
            />
          )
        })}
      </Group>
    </div>
  )
}

function Group({ title, empty, children }: { title: string; empty: string; children: ReactNode[] }) {
  return (
    <section>
      <h3 className="label">{title}</h3>
      {children.length ? <div className="taplist">{children}</div> : <p className="unit">{empty}</p>}
    </section>
  )
}

function InPlace({ open, summary, children }: { open: boolean; summary: ReactNode; children: ReactNode }) {
  const ref = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    if (!open || !ref.current) return
    ref.current.open = true
    ref.current.scrollIntoView({ block: 'center' })
  }, [open])
  return (
    <details ref={ref}>
      <summary className="taprow">{summary}</summary>
      <div className="taprow-more">{children}</div>
    </details>
  )
}
