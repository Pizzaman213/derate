/** Commands that put the coordinator's /v1 endpoint on the operator's tailnet.
 *
 *  Pure on purpose: `check.mjs` bundles with esbuild's `platform: 'neutral'`,
 *  so this module may not import React. Scope is the OpenAI endpoint only --
 *  nothing here joins a node. Funnel is deliberately absent: it publishes the
 *  endpoint to the public internet, and that is not a copy-paste decision. */

export type TailscaleStep = { title: string; note: string; command: string }

export const DEFAULT_PORT = 8080

/** The port the coordinator listens on, read off the origin this page was
 *  served from. An empty or unparseable value falls back to the default. */
export function portFromOrigin(origin: string): number {
  try {
    const u = new URL(origin)
    if (u.port) return Number(u.port)
    return u.protocol === 'https:' ? 443 : u.protocol === 'http:' ? 80 : DEFAULT_PORT
  } catch {
    return DEFAULT_PORT
  }
}

/** The name the machine takes on the tailnet, so the endpoint is always
 *  https://derate-api.<tailnet>.ts.net. */
export const HOSTNAME = 'derate-api'

/** A tailnet domain as Tailscale prints it (tail1234.ts.net). Anything else
 *  is ignored and the placeholder stays, so a typo never lands in a command. */
export function cleanTailnet(raw: string): string | null {
  const t = raw.trim().toLowerCase().replace(/^https?:\/\//, '').replace(/\/.*$/, '')
  const m = t.match(/^(?:[a-z0-9-]+\.)?([a-z0-9-]+\.ts\.net)$/)
  return m?.[1] ?? null
}

export function tailscaleSteps(port: number, tailnetRaw = ''): TailscaleStep[] {
  const p = Number.isInteger(port) && port > 0 && port < 65536 ? port : DEFAULT_PORT
  const domain = cleanTailnet(tailnetRaw) ?? '<tailnet>.ts.net'
  const url = `https://${HOSTNAME}.${domain}`
  return [
    {
      title: 'Set it all up with one command',
      note: `Run on the machine running the coordinator. Installs Tailscale, joins your tailnet as "${HOSTNAME}" (it prints a login link to approve) and publishes :${p} to your tailnet only. On a headless box, add --auth-key=<your key> to the \`tailscale up\` part.`,
      command: `curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up --hostname=${HOSTNAME} && sudo tailscale serve --bg --https=443 http://localhost:${p}`,
    },
    {
      title: 'Check it',
      note: `Should list ${url} proxying to localhost:${p}. Use ${url}/v1 as the OpenAI base URL.`,
      command: 'tailscale serve status',
    },
    {
      title: 'Test from another tailnet device',
      note: 'Use a key from Usage → Keys in place of the placeholder. The /v1 key check still applies.',
      command: `curl ${url}/v1/models -H "Authorization: Bearer <your derate- key>"`,
    },
  ]
}
