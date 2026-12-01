// What every check shares: the repo root, the base the change is measured from,
// which files changed, and a line reader that counts lines the way `wc -l` does.
import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'

export const git = (...a) => execFileSync('git', a, { encoding: 'utf8', maxBuffer: 1 << 28 }).trim()

export const root = git('rev-parse', '--show-toplevel')
process.chdir(root)

export const baseRef = process.env.VALIDATE_BASE || 'dev'
export const base = (() => {
  try { return git('merge-base', 'HEAD', baseRef) } catch {
    console.error(`No merge-base between HEAD and '${baseRef}'. Fetch it, or set VALIDATE_BASE=<ref>.`)
    process.exit(1)
  }
})()

export const allow = existsSync('.omp/validate.allow.json')
  ? JSON.parse(readFileSync('.omp/validate.allow.json', 'utf8')) : {}
export const allowedPath = (p) => (allow.paths ?? []).some((x) => p.startsWith(x))

const lines = (s) => s.split('\n').filter((l, i, a) => i < a.length - 1 || l !== '')
export const read = (p) => lines(readFileSync(p, 'utf8'))
export const lineCount = (text) => lines(text).length

export const untracked = git('ls-files', '-o', '--exclude-standard').split('\n').filter(Boolean)
// A file that was only moved (R100) has no changed line, so it is not "changed": every
// per-change check would otherwise re-litigate the whole moved tree. `-l` lifts git's rename
// limit, past which a large move silently reports every file as added instead.
const tracked = git('diff', '--name-status', '-M', '-l100000', '--diff-filter=ACMR', base)
  .split('\n').filter(Boolean).map((l) => l.split('\t'))
  .filter(([status]) => status !== 'R100').map((cols) => cols[cols.length - 1])
export const changed = [...new Set([...tracked, ...untracked])].filter((p) => existsSync(p) && !allowedPath(p))
export const allFiles = () => [...new Set([...git('ls-files').split('\n'), ...untracked])].filter((p) => p && existsSync(p))
