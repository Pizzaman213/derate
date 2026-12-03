// Holds Settings → About (ScopeCards.tsx) to the product it describes.
//
// The page is static prose, so nothing re-reads it when the product moves:
// on 2026-12-02 it still listed "Prefix cache hit rate" and "Alerting" as not
// built, both long shipped, and cited agents/E-planner.md and
// 00-architecture.md after both were deleted. Two classes, one section each:
//
//   1. A "Not built yet" row for something the UI already shows -- pinned by
//      the source that shows it, so a row coming back fails here.
//   2. A citation of a document that no longer exists in the checkout.
//
// Reads the .tsx as text: the arrays are literals, and bundling the component
// would pull in React for no assertion that needs it.
//
//   cd derate/core/frontend && node src/tabs/settings/scope.check.mjs
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { report } from '../../check/harness.mjs'

const { check, done } = report()
const here = (rel) => fileURLToPath(new URL(rel, import.meta.url))
const REPO = here('../../../../../../')
const source = readFileSync(here('./ScopeCards.tsx'), 'utf8')
const notBuilt = source.slice(source.indexOf('const NOT_BUILT'), source.indexOf(']\n', source.indexOf('const NOT_BUILT')))
check(notBuilt.length > 0, 'the "Not built yet" list was found')

// ── 1. shipped features are not "not built" ─────────────────────────────────

const SHIPPED = [
  ['Prefix cache', '../models/LivePanel.tsx', 'prefix_cache_hit_pct'],
  ['Alerting', '../../sidebar/AlertsSection.tsx', 'export'],
]
for (const [label, file, marker] of SHIPPED) {
  const ships = existsSync(here(file)) && readFileSync(here(file), 'utf8').includes(marker)
  check(ships, `${label} ships (${file} has ${marker}) -- or drop this row from the check`)
  check(!notBuilt.includes(label), `"${label}" is not listed as not built`)
}

// ── 2. every document cited exists ───────────────────────────────────────────

const cited = [...source.matchAll(/[\w./-]+\.md\b/g)].map((m) => m[0])
for (const doc of new Set(cited)) {
  const found = existsSync(REPO + doc) || existsSync(REPO + 'docs/' + doc)
  check(found, `cited ${doc} exists in the checkout`)
}
check(!/agents\/E-planner|00-architecture/.test(source), 'no citation of the deleted build journal')

done()
