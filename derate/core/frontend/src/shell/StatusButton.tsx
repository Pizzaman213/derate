import { useEffect, useState } from 'react'
import { Dialog } from '../components/Dialog'
import { Lamp } from '../components/Lamp'
import { Sidebar } from '../sidebar/Sidebar'
import { useAlertRows } from '../sidebar/useAlertRows'
import { useCluster, useRouting } from '../state/resources'
import { useRouter } from '../state/router'

interface Roster {
  nodes: number
  healthy: number
  serving: number
}

const nodeCount = (r: Roster) => `${r.nodes} node${r.nodes === 1 ? '' : 's'}`

/** The pill's sentence, its label's and the sheet's. */
const rosterLine = (r: Roster): string => `${nodeCount(r)} · ${r.healthy} healthy · ${r.serving} serving`

/** Null until the cluster has been read. */
function useRoster(): Roster | null {
  const cluster = useCluster()
  const routing = useRouting()
  if (!cluster.data) return null
  const { nodes, deployments } = cluster.data
  // Served names with a healthy target, provider-served ones included; the
  // deployments count stands in only until routing has answered.
  const serving = routing.data
    ? routing.data.filter((c) => c.targets.some((t) => t.healthy)).length
    : deployments.filter((d) => d.state === 'ready' || d.state === 'degraded').length
  return { nodes: nodes.length, healthy: nodes.filter((n) => n.healthy).length, serving }
}

/** The roster pill on a phone, where there is no room for a sidebar: tap it for
 *  the whole sidebar as a sheet. It counts what is wrong, so an alert is seen
 *  without opening anything. It stays when the cluster could not be read
 *  (`null`): the alerts are behind it. */
export function StatusButton() {
  const roster = useRoster()
  const [open, setOpen] = useState(false)
  const { route } = useRouter()
  const alerts = useAlertRows()
  // A row in the sidebar opens a sheet or another screen; this gets out of the way.
  useEffect(() => setOpen(false), [route.sheet, route.dest])

  const wrong = alerts.length ? `${alerts.length} alert${alerts.length === 1 ? '' : 's'}` : null
  return (
    <>
      <button
        type="button"
        className="statuspill"
        aria-haspopup="dialog"
        aria-label={`Status: ${roster ? rosterLine(roster) : 'cluster not read'}${wrong ? ` · ${wrong}` : ''}`}
        onClick={() => setOpen(true)}
      >
        <Lamp
          signal={
            alerts.some((a) => a.severity === 'fault')
              ? 'fault'
              : alerts.length || (roster && roster.healthy < roster.nodes)
                ? 'warn'
                : roster?.nodes
                  ? 'live'
                  : 'idle'
          }
          label=""
        />
        {roster ? nodeCount(roster) : 'Status'}
        {wrong ? ` · ${wrong}` : roster ? ` · ${roster.serving} serving` : ''}
      </button>
      {open ? (
        <Dialog title="Status" onClose={() => setOpen(false)} className="statussheet">
          <p className="unit">{roster ? rosterLine(roster) : 'The cluster has not been read.'}</p>
          <aside aria-label="Status">
            <Sidebar />
          </aside>
        </Dialog>
      ) : null}
    </>
  )
}
