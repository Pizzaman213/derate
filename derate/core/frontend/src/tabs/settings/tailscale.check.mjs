// Verifier for tailscale.ts. Hermetic: no coordinator, no Python.
//   node derate/core/frontend/src/tabs/settings/tailscale.check.mjs
import { execFileSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const out = mkdtempSync(join(tmpdir(), 'tailscale-'))
const bundle = join(out, 'bundle.mjs')
execFileSync('npx', ['esbuild', join(here, 'tailscale.ts'), '--bundle', '--format=esm', `--outfile=${bundle}`], {
  stdio: 'pipe',
  cwd: join(here, '..', '..', '..'),
})
const { tailscaleSteps, portFromOrigin, cleanTailnet, HOSTNAME } = await import(pathToFileURL(bundle).href)

let failures = 0
const check = (name, actual, expected) => {
  const ok = JSON.stringify(actual) === JSON.stringify(expected)
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${ok ? '' : ` -- got ${JSON.stringify(actual)}`}`)
  if (!ok) failures++
}

const steps = tailscaleSteps(8088)
check('step order', steps.map((s) => s.title), ['Set it all up with one command', 'Check it', 'Test from another tailnet device'])
check('hostname', HOSTNAME, 'derate-api')
check('one-liner', steps[0].command,
  'curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up --hostname=derate-api && sudo tailscale serve --bg --https=443 http://localhost:8088')
check('placeholder tailnet', steps[2].command.includes('https://derate-api.<tailnet>.ts.net/v1/models'), true)
check('tailnet filled', tailscaleSteps(8088, 'https://Tail1234.ts.net/')[2].command.includes('https://derate-api.tail1234.ts.net/v1/models'), true)
check('full machine name accepted', cleanTailnet('derate-api.tail1234.ts.net'), 'tail1234.ts.net')
check('junk tailnet refused', cleanTailnet('evil.com; rm -rf /'), null)
check('injection stays out', tailscaleSteps(8088, 'a.ts.net"; rm -rf /').some((s) => s.command.includes('rm -rf')), false)
check('bad port falls back', tailscaleSteps(0)[0].command.endsWith('localhost:8080'), true)
check('no funnel command', steps.some((s) => /tailscale funnel/.test(s.command)), false)
check('no real-looking key', steps.some((s) => /derate-[A-Za-z0-9]+_/.test(s.command) || /tskey-[A-Za-z0-9]/.test(s.command)), false)
check('origin port', portFromOrigin('http://host:8088'), 8088)
check('origin https default', portFromOrigin('https://host'), 443)
check('garbage origin', portFromOrigin('nope'), 8080)

rmSync(out, { recursive: true, force: true })
process.exit(failures ? 1 : 0)
