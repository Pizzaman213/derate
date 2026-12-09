// What the verifiers are pointed at, read once and with no side effect, and
// the two small helpers every caller of fetch needs.
//
// auth.mjs logs in the moment it is imported, which is right for a verifier
// and wrong for uitask.mjs: that one has to decide whether the origin may be
// touched at all BEFORE anything talks to it. So the settings live here, and
// both import them.

import { readFileSync } from 'node:fs'

/** `url`'s origin (`http://localhost:18750`), or null when it is not a URL.
 *  Origins are compared parsed, never by string prefix: `LOCALHOST`, a
 *  trailing slash and a path all name the same coordinator, and
 *  `http://localhost:18750.example` names another one. */
export const originOf = (url) => {
  try {
    return new URL(url).origin
  } catch {
    return null
  }
}

const RAW_ORIGIN = process.env.DERATE_CHECK_ORIGIN ?? 'http://localhost:8088'
export const ORIGIN = originOf(RAW_ORIGIN) ?? RAW_ORIGIN
export const USER = process.env.DERATE_CHECK_ADMIN_USER ?? ''
export const API_KEY = process.env.DERATE_CHECK_API_KEY ?? ''

/** The admin password. A file (the testbed's `creds`, mode 0600) wins over
 *  the variable when both are set: the file is the one that names a specific
 *  coordinator, and a shell that still exports the live admin's password must
 *  not send it to a test bed. A file keeps it off command lines too. */
export const PASSWORD = (() => {
  const file = process.env.DERATE_CHECK_ADMIN_PASSWORD_FILE
  if (!file) return process.env.DERATE_CHECK_ADMIN_PASSWORD ?? ''
  try {
    return readFileSync(file, 'utf8').trim()
  } catch (e) {
    throw new Error(`DERATE_CHECK_ADMIN_PASSWORD_FILE=${file} cannot be read (${e.code}): point it at the bed's creds file`)
  }
})()

/** The URL and the method of a `fetch(input, init)` call, however it was made. */
export const urlOf = (input) => (typeof input === 'string' ? input : input instanceof URL ? input.href : input.url)
export const methodOf = (input, init = {}) =>
  (init.method ?? (typeof input === 'object' && 'method' in input ? input.method : 'GET')).toUpperCase()
