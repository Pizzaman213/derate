import { useState } from 'react'
import { Copyable } from '../../components/Copyable'
import { cleanTailnet, HOSTNAME, portFromOrigin, tailscaleSteps } from './tailscale'

/** Settings -> Connection -> Tailscale: the commands that make the /v1
 *  endpoint reachable from the operator's tailnet. Static text built from this
 *  page's own port; it calls no route and stores nothing. Tailnet only --
 *  Funnel is not offered (see `tailscale.ts`). */
export function TailscaleCard() {
  const [open, setOpen] = useState(false)
  const [tailnet, setTailnet] = useState('')
  const steps = tailscaleSteps(portFromOrigin(window.location.origin), tailnet)

  return (
    <div className="card2">
      <h3>Tailscale</h3>
      <div className="unit" style={{ marginBottom: 'var(--space-8)' }}>
        Reach the OpenAI-compatible <span className="mono">/v1</span> endpoint from any device
        on your tailnet.
      </div>
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? 'Hide setup' : 'Tailscale setup'}
      </button>
      {open && (
        <div className="fld" style={{ margin: 'var(--space-9) 0 0', maxWidth: 360 }}>
          <label htmlFor="ts-tailnet">Your tailnet domain (optional)</label>
          <input
            id="ts-tailnet"
            type="text"
            autoComplete="off"
            placeholder="tail1234.ts.net"
            value={tailnet}
            onChange={(e) => setTailnet(e.target.value)}
          />
          <div className="unit">
            {tailnet && !cleanTailnet(tailnet)
              ? 'That is not a *.ts.net name; the placeholder stays.'
              : `Fills in the address. Find it in the Tailscale admin console under DNS. The machine is named ${HOSTNAME}.`}
          </div>
        </div>
      )}
      {open && (
        <ol style={{ margin: 'var(--space-9) 0 0', paddingLeft: 'var(--space-9)' }}>
          {steps.map((s) => (
            <li key={s.title} style={{ marginBottom: 'var(--space-9)' }}>
              <strong>{s.title}</strong>
              <div className="unit" style={{ margin: 'var(--space-3) 0 var(--space-6)' }}>
                {s.note}
              </div>
              <Copyable text={s.command} />
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}
