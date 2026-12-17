// Did a secret reach the screen? Asked of every page the browser checks open.
import { execFileSync } from 'node:child_process'
import { PY_ROOT } from './harness.mjs'

// Whether a secret reached the screen is asked with the server's own
// Redactor, primed with the REAL stored values -- not with a shape heuristic
// run over the page text. The first cut of this used looks_like_secret() on
// every long word and flagged `audeering/wav2vec2-...`: a model id is exactly
// as long and as random-looking as a key, so a shape test over rendered text
// can only cry wolf. Comparing against what is actually in the store cannot.
const storedSecrets = (text) =>
  JSON.parse(execFileSync('python3', ['-c', [
    'import json, sys',
    'from backend.serving.providers.state.secrets import Redactor, SecretStore',
    'store = SecretStore()',
    'values = [v for v in store._load_file().values() if v]',
    'values += [v for k, v in __import__("os").environ.items() if k.endswith("_API_KEY") and v]',
    // The ChatGPT sign-in tokens live in oauth.json, not secrets.json.
    'from backend.core.paths import data_dir',
    'from backend.serving.providers.state.oauth_store import OAuthStore',
    'values += [v for v in OAuthStore(data_dir() / "oauth.json", redactor=Redactor()).token_values() if v]',
    'r = Redactor()',
    '[r.remember(v) for v in values]',
    'text = sys.stdin.read()',
    'print(json.dumps({"known": len(values), "leaked": r.contains_secret(text)}))',
  ].join('\n')], { input: text, cwd: PY_ROOT, encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 }))

/** derate's own key shape. Mirrors api/redact.ts KEY_PATTERN. Unlike a provider
 *  key this one has a fixed, unmistakable shape, so a shape test over the
 *  rendered text cannot cry wolf the way the one above did. */
const KEY_PATTERN = /\bderate-[a-z0-9]{10}_[A-Za-z0-9_-]{32,}/

/** What of ours is readable in a page's text: `known` is how many stored
 *  secrets there were to look for, so "none found" can say out of how many. */
export function leaks(text) {
  const { known, leaked } = storedSecrets(text)
  return { known, stored: leaked, derateKey: KEY_PATTERN.test(text) }
}
