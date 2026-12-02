import { AppIcon } from '../../components/AppIcon'
import { Lamp } from '../../components/Lamp'
import { plainClick, useRouter } from '../../state/router'
import { useTopology } from '../../state/resources'
import { lampOf, openUrl, sharedSignInWarning } from '../../tabs/apps/apps'

/** The apps running on the coordinator, in its node sheet. Read off the
 *  topology node's `apps` -- the same entries the Cluster tab's machine block
 *  draws -- and mounted only for the coordinator's node, so the topology poll
 *  it brings runs only while that sheet is open. Silent when nothing is
 *  installed. `identities` are this machine's other names, for Open. */
export function NodeApps({ nodeId, identities }: { nodeId: string; identities: (string | null | undefined)[] }) {
  const topology = useTopology()
  const { linkTo, navigate } = useRouter()
  const here = topology.data?.nodes.find((n) => n.node_id === nodeId)?.apps ?? []
  if (here.length === 0) return null
  return (
    <>
      <div className="sub">apps</div>
      {here.map((a) => {
        const lamp = lampOf(a.state, true)
        const target = openUrl(a, window.location, identities)
        return (
          <div key={a.id}>
            <div className="row">
              <span className="wapp">
                <Lamp signal={lamp.signal} hollow={lamp.hollow} label={`${a.title}: ${a.state_label}`} />
                <AppIcon name={a.title} src={a.icon_url} size={20} />
                <a
                  href={linkTo({ dest: 'apps' })}
                  onClick={(e) => {
                    if (!plainClick(e)) return
                    e.preventDefault()
                    navigate({ dest: 'apps' })
                  }}
                >
                  {a.title}
                </a>
                {a.model ? <span className="unit">{a.model}</span> : null}
              </span>
              {a.state === 'running' ? (
                <a className="mono" href={target.url} target="_blank" rel="noreferrer">
                  :{a.ui_port}
                </a>
              ) : (
                <span className="unit">{a.state_detail ?? a.state_label}</span>
              )}
            </div>
            {a.state === 'running' && target.sharesSignIn ? (
              <div className="unit">{sharedSignInWarning(a.title)}</div>
            ) : null}
          </div>
        )
      })}
    </>
  )
}
