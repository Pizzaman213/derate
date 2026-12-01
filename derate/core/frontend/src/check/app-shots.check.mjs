// scripts/app-shots.mjs, without a browser: the argument contract that
// `python3 -m backend.serving.apps shots` depends on, the file names it
// writes, and that no --paths entry can send the browser (and the password)
// off the --url origin. Lives under src/ because check.mjs discovers here.
import { report } from './harness.mjs'

const S = await import('../../scripts/app-shots.mjs')
const { check, done } = report()

const throws = (argv) => {
  try {
    S.parse(argv)
    return ''
  } catch (e) {
    return e.message
  }
}

// Exactly what the CLI sends.
let o = S.parse(['--url', 'http://127.0.0.1:9119', '--out', '/tmp/shots', '--width', '1440', '--height', '900'])
check(o.url === 'http://127.0.0.1:9119' && o.out === '/tmp/shots' && o.width === 1440 && o.height === 900, 'the CLI\'s base argv parses')
check(JSON.stringify(o.paths) === '["/"]' && o.user === undefined, 'no --paths means the home page, no sign-in')
o = S.parse(['--url', 'http://127.0.0.1:9119', '--out', 'd', '--width', '1440', '--height', '900', '--paths', '/,/chat', '--user', 'derate', '--password-env', 'HERMES_PASSWORD'])
check(JSON.stringify(o.paths) === '["/","/chat"]', '--paths splits on commas')
check(o.user === 'derate' && o.passwordEnv === 'HERMES_PASSWORD', '--user and --password-env carry the NAME of the variable, never the password')

// Refusals.
check(/required/.test(throws(['--url', 'http://x'])), '--out is required')
check(/http:\/\/ or https:\/\//.test(throws(['--url', 'file:///etc', '--out', 'd'])), 'only http(s) urls')
check(/needs --user/.test(throws(['--url', 'http://x', '--out', 'd', '--password-env', 'P'])), '--password-env needs --user')
check(/unknown argument --password/.test(throws(['--url', 'http://x', '--out', 'd', '--password', 'hunter2'])), 'there is no --password flag to put a secret in argv')
check(/not \/\/evil\.example\/x/.test(throws(['--url', 'http://x', '--out', 'd', '--paths', '//evil.example/x'])), 'a scheme-relative //host path is refused')
check(/not https:\/\/evil/.test(throws(['--url', 'http://x', '--out', 'd', '--paths', 'https://evil.example/'])), 'an absolute URL is refused')
check(/not chat/.test(throws(['--url', 'http://x', '--out', 'd', '--paths', 'chat'])), 'a path starts with /')
check(/not \/\\\\evil/.test(throws(['--url', 'http://x', '--out', 'd', '--paths', '/\\\\evil.example'])), 'a backslash path (read as // by browsers) is refused')
check(/at most 9/.test(throws(['--url', 'http://x', '--out', 'd', '--paths', '/1,/2,/3,/4,/5,/6,/7,/8,/9,/10'])), 'at most nine paths, numbered 01..09')
check(/whole number/.test(throws(['--url', 'http://x', '--out', 'd', '--width', 'wide'])), 'width is a number')

// File names.
check(S.slugOf('/') === 'home' && S.slugOf('/chat') === 'chat', 'slugs')
check(S.slugOf('/chat/sessions?x=1#y') === 'chat-sessions', 'query and fragment are not in the file name')
check(S.slugOf('/Settings/API Keys') === 'settings-api-keys', 'a slug is lower-case and file-name safe')
done()
