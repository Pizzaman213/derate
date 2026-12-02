import type { NodeProps } from '@xyflow/react'
import { AppIcon } from '../../../components/AppIcon'
import { BlockFrame } from '../../../components/BlockFrame'
import { Icon } from '../../../components/Icon'
import { plainClick, useRouter } from '../../../state/router'
import { lampOf, openUrl } from '../../apps/apps'
import { lastCallText, usageLine } from '../clients'
import { Socket, SocketLabel, socket } from './editor'
import type { BlockNode } from './Terminals'

/** An app on this cluster: a client of /v1, wired from API Output, with what
 *  its own key sent. Read-only -- nothing here is in the draft, so there is no
 *  remove and the wire cannot be cut; the app is managed on /apps. Its title
 *  goes there; Usage goes to its key's page; Open follows the same
 *  other-host rule as the Apps card, so the session cookie stays home. */
export function AppBlock({ data, selected }: NodeProps<BlockNode<'app'>>) {
  const { linkTo, navigate } = useRouter()
  const { app, sockets, hosts } = data.block
  const input = socket(sockets, 'in')
  const lamp = lampOf(app.state, true)
  const target = openUrl(app, window.location, hosts)
  const go = (e: React.MouseEvent, patch: Parameters<typeof navigate>[0]) => {
    if (!plainClick(e)) return
    e.preventDefault()
    navigate(patch)
  }
  return (
    <div className="wnode">
      <BlockFrame
        title={app.title}
        sub="app · calls /v1 with its own key"
        signal={{ value: lamp.signal, label: `${app.title}: ${app.state_label}` }}
        selected={selected}
        meta={<AppIcon name={app.title} src={app.icon_url} size={20} />}
      >
        <div className="wport">
          <Socket spec={input} />
          <SocketLabel spec={input} />
        </div>
        <div className="wapp-rows">
          <span className="unit">{app.model ? `model ${app.model}` : app.state_label}</span>
          <span className="unit mono">{usageLine(app.usage)}</span>
          <span className="unit">{lastCallText(app.last_used_at, Date.now() / 1000)}</span>
          <span className="wapp-links">
            <a className="nodrag" href={linkTo({ dest: 'apps' })} onClick={(e) => go(e, { dest: 'apps' })}>
              Apps
            </a>
            {app.key_id ? (
              <a
                className="nodrag"
                href={linkTo({ dest: 'usage', sub: 'keys', key: app.key_id })}
                onClick={(e) => go(e, { dest: 'usage', sub: 'keys', key: app.key_id! })}
              >
                Usage →
              </a>
            ) : null}
            {app.state === 'running' ? (
              <a className="nodrag mdl-extlink" href={target.url} target="_blank" rel="noopener noreferrer">
                Open <Icon name="external-link" size={12} decorative />
              </a>
            ) : null}
          </span>
        </div>
      </BlockFrame>
    </div>
  )
}
