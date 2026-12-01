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
  AppDefinition,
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
}

// fetchOk already sends content-type: application/json.
const json = (method: string, body?: unknown): RequestInit => ({
  method,
  ...(body === undefined ? {} : { body: JSON.stringify(body) }),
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
  }
}
