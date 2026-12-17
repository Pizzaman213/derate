// Every screen the browser verifiers open: shell/screens.check.mjs at desktop
// width and shell/phone.check.mjs at phone width.
//
// Destinations, panes and sections are read out of state/routes.ts rather than
// written down here. This was once a literal array of seven paths, and the day
// an eighth destination shipped the only verifier that opens a real browser did
// not know it existed: a list stops covering the newest thing at exactly the
// moment somebody adds one.
//
// Import check/auth.mjs before calling this: the ids below come off the live
// coordinator, through its authenticated fetch. A hardcoded id rots the moment
// the cluster changes, and a verifier that silently walks a 404 is worse than
// one that does not walk it at all.
import { ORIGIN } from './auth.mjs'
import { load } from './harness.mjs'

const get = (path) =>
  fetch(`${ORIGIN}${path}`)
    .then((r) => r.json())
    .catch(() => null)

/** `{ screens: [name, path][], someModel }`. The name is the file the screen is
 *  captured to, so it is the FIRST path segment for a destination: the whole
 *  path as a name would be a subdirectory the write fails on. */
export async function screenList() {
  const [models, topology, deployments, keys] = await Promise.all(
    ['/api/models', '/api/topology', '/api/deployments', '/api/keys'].map(get),
  )
  const someNode = topology?.nodes?.[0]?.node_id ?? null
  // A live row is preferred: the sheet of a stopped one is mostly dashes, and
  // asking a stopped one for its log costs a cross-node read of the agent's log.
  const depRank = (s) =>
    s === 'ready' ? 0 : s === 'degraded' ? 1 : s === 'launching' || s === 'planned' ? 2 : 3
  const depRows = Array.isArray(deployments) ? deployments : (deployments?.deployments ?? [])
  const someDep = [...depRows].sort((a, b) => depRank(a.state) - depRank(b.state))[0]?.served_name ?? null
  // The model page plans what it opens, so a model serving here is preferred:
  // the first listed may be one no machine here has an engine image for, and its
  // plan answers a true 400 (Audio8-TTS on the 3090 bed, no amd64 tts image).
  const modelRows = models?.models ?? (Array.isArray(models) ? models : [])
  const serving = new Set(depRows.filter((d) => d.state === 'ready').map((d) => d.model_id))
  const someModel = (modelRows.find((m) => serving.has(m.model_id)) ?? modelRows[0])?.model_id ?? null
  // A key that exists on this coordinator, for its detail page. Setup always
  // leaves one (the default key).
  const someKey = Array.isArray(keys) ? (keys.find((k) => !k.is_admin_key) ?? keys[0])?.key_id : null

  const routes = await load(import.meta.url, '../state/routes.ts')
  const blank = routes.parse('/')
  const screens = routes.DESTINATIONS.map((dest) => {
    const path = routes.href({ ...blank, dest })
    return [path.split(/[/?]/)[1], path]
  })
  // The panes of /usage and the sections of /settings are not destinations;
  // each one's default is the bare name above.
  for (const sub of routes.USAGE_SUBS) {
    if (sub !== 'overview') screens.push([`usage-${sub}`, routes.href({ ...blank, dest: 'usage', sub })])
  }
  for (const section of routes.SETTINGS_SUBS) {
    if (section !== 'connection') {
      screens.push([`settings-${section}`, routes.href({ ...blank, dest: 'settings', section })])
    }
  }
  if (someModel) screens.push(['model-detail', `/models/${someModel}`])
  if (someNode) screens.push(['node-sheet', `/cluster?open=node:${someNode}`])
  if (someDep) screens.push(['dep-sheet', `/dashboard?open=dep:${encodeURIComponent(someDep)}`])
  if (someKey) screens.push(['keys-detail', routes.href({ ...blank, dest: 'usage', sub: 'keys', key: someKey })])
  return { screens, someModel }
}
