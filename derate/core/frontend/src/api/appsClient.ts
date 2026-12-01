// The Apps routes, split out of client.ts (which is at its line budget) and
// spread into `httpBackend` there. A factory taking `req` rather than a module
// that imports it from client.ts, so the two files do not import each other.
//
// Every one goes through the ordinary scrubbed `req`, the password routes
// included: `installApp` and `resetAppPassword` answer `login.password_once`,
// the app's generated dashboard password, and redact.ts's KEY_LIKE matches
// whole field names only, so `password_once` passes through intact. That is
// pinned by apps.check.mjs, so a KEY_LIKE change that starts masking it fails
// a verifier instead of revealing `***`. The password is shown once in
// RevealModal; derate keeps no copy, and it lives in the app container's
// environment (`docker inspect`).

import type {
  AppAbout,
  AppDefinition,
  AppEntry,
  AppDraft,
  AppStarted,
  AppsReport,
  AppValidation,
} from './appsTypes'

type Req = <T>(path: string, init?: RequestInit) => Promise<T>

export interface AppsBackend {
  /** `GET /api/apps`: both catalogs, each app's container state, job and
   *  the served models judged against its needs. */
  apps(): Promise<AppsReport>
  /** `POST /api/apps/reload`: re-read both catalog folders. */
  reloadApps(): Promise<AppsReport>
  installApp(id: string, model: string): Promise<AppStarted>
  startApp(id: string): Promise<{ ok: boolean }>
  stopApp(id: string): Promise<{ ok: boolean }>
  restartApp(id: string): Promise<{ ok: boolean }>
  setAppModel(id: string, model: string): Promise<AppStarted>
  resetAppPassword(id: string): Promise<AppStarted>
  rotateAppKey(id: string): Promise<AppStarted>
  appLogs(id: string, tail: number): Promise<{ lines: string[] }>
  removeApp(id: string, purge: boolean): Promise<{ removed: boolean; purged: boolean }>
  validateApp(body: { yaml?: string; draft?: AppDraft; check_image?: boolean }): Promise<AppValidation>
  importApp(url: string): Promise<AppValidation>
  appDefinition(id: string): Promise<AppDefinition>
  saveAppDefinition(id: string, body: { yaml?: string; draft?: AppDraft }): Promise<{ ok: boolean }>
  deleteAppDefinition(id: string): Promise<{ deleted: boolean }>
  /** `GET /api/apps/{id}/about`: README and the changelog section, on demand. */
  appAbout(id: string): Promise<AppAbout>
  /** Raw image bytes, custom apps only (a built-in answers 409). Lands as
   *  `icon.<ext>`. */
  uploadAppIcon(id: string, file: File): Promise<{ ok: boolean; app: AppEntry }>
  /** Appends one screenshot; the server picks its file name, answers it as
   *  `file`, and refuses past the limit. */
  addAppScreenshot(id: string, file: File, caption: string): Promise<{ ok: boolean; app: AppEntry; file: string }>
  captionAppScreenshot(id: string, file: string, caption: string): Promise<{ ok: boolean; app: AppEntry }>
  /** `order` names every current screenshot file exactly once. */
  orderAppScreenshots(id: string, order: string[]): Promise<{ ok: boolean; app: AppEntry }>
  /** The icon, or one screenshot by its file name. */
  deleteAppMedia(id: string, what: 'icon' | { screenshot: string }): Promise<{ ok: boolean; app: AppEntry }>
}

// fetchOk already sends content-type: application/json.
const json = (method: string, body?: unknown): RequestInit => ({
  method,
  ...(body === undefined ? {} : { body: JSON.stringify(body) }),
})

// A raw image body: the file's own type, and its base name in `x-file-name`.
// The server checks both against the bytes and refuses a file whose name,
// type and content disagree (a .png that is really SVG); the name is used only
// for its extension and never becomes a path. The type replaces fetchOk's
// default JSON content-type. Over the size cap the report's `media_limits`
// publishes, the server answers 413 `payload_too_large`.
const raw = (method: string, file: File): RequestInit => ({
  method,
  body: file,
  headers: {
    'content-type': file.type || 'application/octet-stream',
    // A header value must be printable ASCII or fetch throws; only the
    // extension matters to the server, so anything else becomes "_".
    'x-file-name': (file.name.split(/[\\/]/).pop() ?? '').replace(/[^\x20-\x7e]/g, '_'),
  },
})

export function appsBackend(req: Req): AppsBackend {
  const at = (id: string, rest = '') => `/api/apps/${encodeURIComponent(id)}${rest}`
  return {
    apps: () => req<AppsReport>('/api/apps'),
    reloadApps: () => req<AppsReport>('/api/apps/reload', json('POST')),
    installApp: (id, model) => req<AppStarted>(at(id, '/install'), json('POST', { model })),
    startApp: (id) => req(at(id, '/start'), json('POST')),
    stopApp: (id) => req(at(id, '/stop'), json('POST')),
    restartApp: (id) => req(at(id, '/restart'), json('POST')),
    setAppModel: (id, model) => req<AppStarted>(at(id, '/model'), json('PUT', { model })),
    resetAppPassword: (id) => req<AppStarted>(at(id, '/password'), json('POST')),
    rotateAppKey: (id) => req<AppStarted>(at(id, '/key/rotate'), json('POST')),
    appLogs: (id, tail) => req(at(id, `/logs?tail=${tail}`)),
    removeApp: (id, purge) => req(at(id, `?purge=${purge ? 'true' : 'false'}`), json('DELETE')),
    validateApp: (body) => req<AppValidation>('/api/apps/validate', json('POST', body)),
    importApp: (url) => req<AppValidation>('/api/apps/import', json('POST', { url })),
    appDefinition: (id) => req<AppDefinition>(at(id, '/definition')),
    saveAppDefinition: (id, body) => req(at(id, '/definition'), json('PUT', body)),
    deleteAppDefinition: (id) => req(at(id, '/definition'), json('DELETE')),
    appAbout: (id) => req<AppAbout>(at(id, '/about')),
    uploadAppIcon: (id, file) => req(at(id, '/icon'), raw('PUT', file)),
    addAppScreenshot: (id, file, caption) =>
      req(at(id, `/screenshots${caption ? `?caption=${encodeURIComponent(caption)}` : ''}`), raw('POST', file)),
    captionAppScreenshot: (id, file, caption) =>
      req(at(id, `/screenshots/${encodeURIComponent(file)}`), json('PATCH', { caption })),
    orderAppScreenshots: (id, order) => req(at(id, '/screenshots'), json('PUT', { order })),
    deleteAppMedia: (id, what) =>
      req(at(id, what === 'icon' ? '/icon' : `/screenshots/${encodeURIComponent(what.screenshot)}`), json('DELETE')),
  }
}
