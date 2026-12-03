// The Add app form, pure: the form's own state <-> the server's `AppDraft`.
// The server turns a draft into YAML and back (POST /api/apps/validate), so
// this module never parses YAML -- it only keeps the form honest about what a
// draft can say. definition.check.mjs pins the round trip.
//
// The form holds every number as the text in its input, because an input that
// is half-typed ("80") is not a number yet and must not be coerced into one
// before Validate says so.

import type { AppDefaults, AppDraft, EnvKind } from '../../api/appsTypes'
import { KEY_EXPIRY_DAYS } from '../../api/types'

export interface EnvRow {
  name: string
  kind: EnvKind
  value: string
}

export interface FileRow {
  path: string
  content: string
}

/** A screenshot already in the app's folder: its file name and caption, in
 *  the order the card shows them. */
export interface ShotRow {
  file: string
  caption: string
}

export interface FormState {
  id: string
  title: string
  publisher: string
  licence: string
  blurb: string
  category: string
  /** Comma-separated, as typed. */
  tags: string
  homepage: string
  docs: string
  source: string
  versionTested: string
  versionDate: string
  screenshots: ShotRow[]
  image: string
  arm64: boolean
  amd64: boolean
  port: string
  path: string
  data: string
  command: string
  env: EnvRow[]
  tools: boolean
  minContext: string
  login: boolean
  loginReset: boolean
  userEnv: string
  passwordEnv: string
  files: FileRow[]
  readyPath: string
  readyStatus: string
  rpm: string
  maxConcurrent: string
  expiryDays: string
}

export const ENV_KINDS: { value: EnvKind; label: string }[] = [
  { value: 'fixed', label: 'Fixed value' },
  { value: 'base_url', label: 'derate URL (/v1)' },
  { value: 'api_key', label: 'derate key' },
  { value: 'model', label: 'Chosen model' },
  { value: 'context', label: 'Model context length' },
]

/** The key lifetimes a key can have, as the Select's string values. */
export const EXPIRY_DAYS = KEY_EXPIRY_DAYS.map(String)

/** A fresh form: the two variables almost every OpenAI-compatible app reads,
 *  and every other default as the server states it (`GET /api/apps`
 *  `defaults`), so the form never restates a number the loader owns. */
export function blankForm(defaults: AppDefaults, categories: string[] = []): FormState {
  return {
    id: '',
    title: '',
    publisher: '',
    licence: '',
    blurb: '',
    // "other" when the server offers it, so a new app is never filed somewhere
    // it was not put; else the first category, else none.
    category: categories.includes('other') ? 'other' : (categories[0] ?? ''),
    tags: '',
    homepage: '',
    docs: '',
    source: '',
    versionTested: '',
    versionDate: '',
    screenshots: [],
    image: '',
    arm64: defaults.arch.length === 0 || defaults.arch.includes('arm64'),
    amd64: defaults.arch.length === 0 || defaults.arch.includes('amd64'),
    port: '',
    path: defaults.ui_path,
    data: '',
    command: '',
    env: [
      { name: 'OPENAI_API_BASE_URL', kind: 'base_url', value: '' },
      { name: 'OPENAI_API_KEY', kind: 'api_key', value: '' },
    ],
    tools: false,
    minContext: '',
    login: false,
    loginReset: true,
    userEnv: '',
    passwordEnv: '',
    files: [],
    readyPath: '',
    readyStatus: '',
    rpm: String(defaults.key.rpm),
    maxConcurrent: String(defaults.key.max_concurrent),
    expiryDays: String(defaults.key.expiry_days),
  }
}

/** "Example App" -> "example-app": a suggestion for the id while it is empty. */
export function slug(title: string): string {
  return title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .replace(/^[^a-z]+/, '')
    .slice(0, 40)
    .replace(/-+$/, '')
}

const int = (text: string): number => {
  const t = text.trim()
  // A non-number is sent as NaN-free 0 and refused by the server with a
  // sentence naming the field; the form never invents a value.
  return /^\d+$/.test(t) ? Number(t) : 0
}

/** Split a command line on whitespace; quoting is not offered, a list in YAML
 *  is the escape hatch for an argument with a space. */
const words = (text: string): string[] => text.trim().split(/\s+/).filter(Boolean)

export function toDraft(f: FormState): AppDraft {
  const status = f.readyStatus
    .split(/[\s,]+/)
    .filter(Boolean)
    .map(int)
  return {
    id: f.id.trim(),
    title: f.title.trim(),
    publisher: f.publisher.trim(),
    licence: f.licence.trim(),
    blurb: f.blurb.trim(),
    image: f.image.trim(),
    arch: [...(f.arm64 ? ['arm64'] : []), ...(f.amd64 ? ['amd64'] : [])],
    ui_port: int(f.port),
    ui_path: f.path.trim() || '/',
    data: f.data.trim() || null,
    command: words(f.command),
    env: f.env
      .filter((r) => r.name.trim())
      .map((r) => ({ name: r.name.trim(), kind: r.kind, value: r.kind === 'fixed' ? r.value : '' })),
    needs: { tools: f.tools, min_context: int(f.minContext) },
    login: f.login ? { user_env: f.userEnv.trim(), password_env: f.passwordEnv.trim(), reset: f.loginReset } : null,
    files: f.files.filter((r) => r.path.trim()).map((r) => ({ path: r.path.trim(), content: r.content })),
    ready: f.readyPath.trim() ? { path: f.readyPath.trim(), status } : null,
    key: { rpm: int(f.rpm), max_concurrent: int(f.maxConcurrent), expiry_days: int(f.expiryDays) },
    category: f.category,
    tags: tagList(f.tags),
    links: { homepage: f.homepage.trim(), docs: f.docs.trim(), source: f.source.trim() },
    version: { tested: f.versionTested.trim(), date: f.versionDate.trim() },
    screenshots: f.screenshots.map((r) => ({ file: r.file, caption: r.caption.trim() })),
  }
}

/** "agent, Tools ,agent" -> ["agent", "tools"]: lower-cased, trimmed, once each. */
export function tagList(text: string): string[] {
  const out: string[] = []
  for (const t of text.split(',')) {
    const tag = t.trim().toLowerCase()
    if (tag && !out.includes(tag)) out.push(tag)
  }
  return out
}

export function fromDraft(d: AppDraft): FormState {
  return {
    id: d.id,
    title: d.title,
    publisher: d.publisher,
    licence: d.licence,
    blurb: d.blurb,
    category: d.category,
    tags: d.tags.join(', '),
    homepage: d.links.homepage,
    docs: d.links.docs,
    source: d.links.source,
    versionTested: d.version.tested,
    versionDate: d.version.date,
    screenshots: d.screenshots.map((r) => ({ ...r })),
    image: d.image,
    // An empty arch list means "not stated", which the form shows as both.
    arm64: d.arch.length === 0 || d.arch.includes('arm64'),
    amd64: d.arch.length === 0 || d.arch.includes('amd64'),
    port: d.ui_port ? String(d.ui_port) : '',
    path: d.ui_path || '/',
    data: d.data ?? '',
    command: d.command.join(' '),
    env: d.env.map((r) => ({ ...r })),
    tools: d.needs.tools,
    minContext: d.needs.min_context ? String(d.needs.min_context) : '',
    login: d.login !== null,
    loginReset: d.login?.reset ?? true,
    userEnv: d.login?.user_env ?? '',
    passwordEnv: d.login?.password_env ?? '',
    files: d.files.map((r) => ({ ...r })),
    readyPath: d.ready?.path ?? '',
    readyStatus: d.ready?.status.join(', ') ?? '',
    rpm: String(d.key.rpm),
    maxConcurrent: String(d.key.max_concurrent),
    expiryDays: String(d.key.expiry_days),
  }
}

/** A GitHub page link, as people copy it, still names the file: the server
 *  rewrites it to the raw form itself, so this only checks it is https. */
export function importUrlProblem(url: string): string | null {
  const u = url.trim()
  if (!u) return 'Paste a link to an app.yaml.'
  if (!/^https:\/\/[^\s/]+\/\S*$/.test(u)) return 'The link must start with https://.'
  return null
}
