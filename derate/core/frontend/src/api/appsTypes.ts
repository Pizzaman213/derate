// The Apps screen's wire shapes: `/api/apps` and the routes under it
// (backend/serving/gateway/apps_api.py). Kept out of types.ts, which is at its
// line budget, the way updateTypes.ts is. Errors on these routes are the
// gateway's ordinary envelope, `{error: {message, type, param, code,
// problems?}}`: ApiError.message is the sentence, and tabs/apps/apps.ts
// `errorLines` adds the problems.

import type { KeyStatus } from './types'

/** Docker's own container state, or `absent` when no container exists. */
export type AppState =
  | 'absent'
  | 'created'
  | 'running'
  | 'exited'
  | 'restarting'
  | 'paused'
  | 'dead'
  | 'removing'
  | 'unknown'

export type AppJobAction = 'install' | 'model' | 'password' | 'rotate'

/** One long operation on one app. The server owns it: `running` is what keeps
 *  Install disabled, never a local "I clicked" flag. */
export interface AppJob {
  action: AppJobAction
  running: boolean
  step: string
  message: string
  error: string | null
  started_at: number
  finished_at: number | null
}

export interface AppInstalled {
  model: string
  key_id: string
  key_name: string
  /** epoch seconds; null never happens for an app key, kept for the type. */
  key_expires_at: number | null
  /** The key's own status, or `missing` when it was deleted under the app. */
  key_status: KeyStatus | 'missing'
  /** When derate renews the key on its own (a few days before expiry); a
   *  renewal restarts the container for a few seconds and keeps the app's
   *  own settings, including the model chosen inside it. */
  key_rotates_at: number | null
  installed_at: number
  installed_by: string
  login_user: string | null
}

/** One served model, judged against an app's `needs`. `reason` is the
 *  server's sentence and renders through Verbatim. */
export interface AppFitModel {
  name: string
  ok: boolean
  reason: string | null
  note: string | null
  context: number | null
  kinds: string[]
}

/** One screenshot, addressed by its file name in the app's screenshots/
 *  folder -- never by position, which a reorder or a delete would shift under
 *  a request in flight. `url` is same-origin
 *  (`/api/apps/{id}/screenshots/{file}?v=`), drawn with a plain `<img>`. */
export interface AppScreenshot {
  file: string
  url: string
  caption: string | null
  width: number
  height: number
}

export interface AppLinks {
  homepage?: string
  docs?: string
  source?: string
}

export interface AppEntry {
  id: string
  title: string
  publisher: string
  licence: string
  blurb: string
  /** One of the report's `categories`. */
  category: string
  tags: string[]
  /** All https; any may be absent. */
  links: AppLinks
  /** The version this entry was tested against, and when. */
  version: { tested: string | null; date: string | null }
  /** Same-origin `/api/apps/{id}/icon?v=`, or null: the card draws a monogram. */
  icon_url: string | null
  screenshots: AppScreenshot[]
  /** Whether `GET /api/apps/{id}/about` has a README / a changelog to show. */
  has_readme: boolean
  has_changelog: boolean
  image: string
  arch: string[]
  ui_port: number
  ui_path: string
  source: 'builtin' | 'custom'
  overrides: boolean
  editable: boolean
  needs: { tools: boolean; min_context: number }
  has_login: boolean
  /** has_login and the app re-reads it on every start; false hides Reset
   *  password (Open WebUI reads WEBUI_ADMIN_* only while it has no users). */
  password_reset: boolean
  installable: boolean
  /** True for an installed app whose definition no longer loads (deleted or
   *  broken): `refusal` says why, `models` is empty, `title` may be only the
   *  id, and only Stop, Start and Remove are offered. */
  orphan: boolean
  /** A container another derate on this machine made: this one has no record of
   *  installing it, refuses every action on it, and `refusal` says so. Absent
   *  on an older gateway. */
  foreign?: boolean
  refusal: string | null
  state: AppState
  /** The server's words for `state` ("Not installed", "Running", "Dead"...).
   *  What the screen shows; `state` is what it decides on. */
  state_label: string
  state_detail: string | null
  installed: AppInstalled | null
  job: AppJob | null
  models: AppFitModel[]
  /** The model Install will start the app on (local before provider, then the
   *  longest context); null when nothing served fits, and `models[].reason`
   *  say why. The model is changed inside the app after that. */
  start_model: string | null
}

export interface CatalogProblem {
  source: 'builtin' | 'custom'
  folder: string
  problem: string
}

/** What a definition gets when it leaves a key out. The Add app form starts
 *  from these, so the screen never restates the server's numbers. */
export interface AppDefaults {
  ui_path: string
  arch: string[]
  key: { rpm: number; max_concurrent: number; expiry_days: number }
}

/** What an icon or a screenshot may be. The server is the gate and publishes
 *  these so the form can say no before a byte is sent. */
export interface MediaLimits {
  icon_types: string[]
  icon_max_bytes: number
  icon_min_px: number
  icon_max_px: number
  screenshot_types: string[]
  screenshot_max_bytes: number
  screenshot_min_width: number
  screenshot_max_width: number
  screenshot_max_height: number
  max_screenshots: number
}

export interface AppsReport {
  host_arch: 'arm64' | 'amd64' | null
  media_limits: MediaLimits
  /** Every category, in the server's order: the filter chips and the form. */
  categories: string[]
  defaults: AppDefaults
  custom_dir: string
  docker: boolean
  docker_reason: string | null
  problems: CatalogProblem[]
  apps: AppEntry[]
}

/** `GET /api/apps/{id}/about`, fetched only when About opens. `changelog` is
 *  the section for `version.tested`, or the newest. */
export interface AppAbout {
  readme: string | null
  changelog: string | null
}

export interface AppLogin {
  user: string
  password_once: string
}

export interface AppStarted {
  started: boolean
  login?: AppLogin | null
}

export type EnvKind = 'fixed' | 'base_url' | 'api_key' | 'model' | 'context'

/** The definition as a form, in the server's shape. The server converts it to
 *  and from YAML both ways, so the screen never parses YAML itself. */
export interface AppDraft {
  id: string
  title: string
  publisher: string
  licence: string
  blurb: string
  image: string
  arch: string[]
  ui_port: number
  ui_path: string
  data: string | null
  command: string[]
  env: { name: string; kind: EnvKind; value: string }[]
  needs: { tools: boolean; min_context: number }
  login: { user_env: string; password_env: string; reset: boolean } | null
  files: { path: string; content: string }[]
  ready: { path: string; status: number[] } | null
  key: { rpm: number; max_concurrent: number; expiry_days: number }
  category: string
  tags: string[]
  /** '' means absent. */
  links: { homepage: string; docs: string; source: string }
  version: { tested: string; date: string }
  /** The manifest's screenshot list, passed through untouched: the form edits
   *  screenshots through the media routes (by file name), from the entry's own
   *  list, never through the draft. */
  screenshots: { file: string; caption: string }[]
}

export interface AppValidation {
  ok: boolean
  problems: string[]
  notes: string[]
  draft: AppDraft | null
  yaml: string | null
}

export interface AppDefinition {
  id: string
  source: 'builtin' | 'custom'
  editable: boolean
  yaml: string
  draft: AppDraft
}

/** What a node on `/api/topology` carries when apps run on it (only the
 *  coordinator's does). */
export interface TopologyApp {
  id: string
  title: string
  state: AppState
  state_label: string
  state_detail: string | null
  model: string | null
  ui_port: number
  ui_path: string
  icon_url: string | null
  /** The app's own derate key: what its traffic is attributed to. */
  key_id: string | null
  /** When that key last made a call (epoch s); null = never. */
  last_used_at: number | null
  /** Its traffic, from the usage rollups (~2 min behind, cached 30 s). Null
   *  means usage is not recorded here (telemetry off or unreadable); zeros
   *  are a real "nothing sent". */
  usage: AppUsage | null
}

/** One app key's traffic over the last `window_s` (a day), from the usage
 *  rollups. The Cluster tab's wire reads the live rate from the metrics
 *  frame's `keys` instead. */
export interface AppUsage {
  window_s: number
  requests: number
  tokens_in: number
  tokens_out: number
}
