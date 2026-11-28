import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './update.ts')
const { check, done } = report()
const base = { channel: 'dev', update_available: null, applying: false }
check(M.channelLabel('dev') === 'dev (latest)', 'dev label')
check(M.updateState({ ...base, channel: 'unknown', update_available: true }) === 'unknown-channel', 'unknown channel wins')
check(M.updateState({ ...base, applying: true, update_available: true }) === 'applying', 'applying beats available')
check(M.updateState({ ...base, update_available: true }) === 'available', 'available')
check(M.updateState({ ...base, update_available: false }) === 'current', 'current')
check(M.updateState(base) === 'unchecked', 'null is unchecked, never current')
check(M.shortDigest('sha256:0123456789abcdef') === '0123456789ab' && M.shortDigest('') === '—', 'digest shortened')
done()
