---
name: derate-ui-test
description: Use when a derate UI change or flow has to be proved by using the UI itself -- clicking through a screen, submitting a form, creating or disabling a key, finishing setup, planning or launching a model from the Models tab -- and any console error, uncaught exception, failed or 4xx/5xx /api request, fault banner, blank screen, redirect or rendered API key during load or any step has to be caught. Also when asked to "test it in the browser", "click through it", or "check the UI for errors".
---

# derate UI test

A task script drives the real UI in headless Chromium, one labelled step at a
time, through `derate/core/frontend/src/check/uitask.mjs`. Every step leaves a
screenshot, the page's accessibility tree and the errors that happened during
it. `report.md` lists them, and the exit code is 0 only when every step ran
clean.

**The watcher sees errors, never a missing success.** A click that did nothing
reports clean. Every step that claims an outcome waits for it on screen
(`await p.getByText('disabled').waitFor()`), or throws.

## Before you start

1. **A throwaway coordinator, never :8088.** The helper writes only to a
   coordinator on this machine, on an 18xxx port, that answers `/healthz` as
   derate does. It checks that before logging in. Bring one up with this
   checkout's code:

   ```bash
   TESTBED_NAME=derate-ui-<you> TESTBED_PORT=187x0 bash .omp/skills/derate-testbed/testbed.sh up
   ```

   Pick a free port (`ss -ltn | grep :187`). Peers' beds are running.
   `DERATE_CHECK_LIVE=1` permits any coordinator **read-only**. Writes from
   the page, from Playwright's request API, over WebSockets and through node's
   `fetch` are blocked and fail the run. `page.route()` and its kin are
   refused, because they would run before the fence, and a write that reaches
   a server anyway fails as `leaked`. Use it only to look. Not blocked: the
   one login POST, `auth.mjs`'s `rawFetch`, a request context you make
   yourself, `node:http`, `curl`.
2. **Build the UI the bed serves.** The bed mounts this checkout's
   `derate/core/frontend/dist`:

   ```bash
   cd derate/core/frontend && npm install && npm run build
   ```

   Rebuild after every UI edit. If you skip the build, you are testing stale
   code.
3. **Environment**, with the password read from the bed's file and never typed
   out:

   ```bash
   DERATE_CHECK_ORIGIN=http://localhost:187x0 \
   DERATE_CHECK_ADMIN_USER=testbed \
   DERATE_CHECK_ADMIN_PASSWORD_FILE=$HOME/.cache/derate-testbed/derate-ui-<you>/creds \
   DERATE_CHECK_UI_OUT=<scratchpad>/ui-<task> \
   node <scratchpad>/<task>.mjs
   ```

   The password file wins over a `DERATE_CHECK_ADMIN_PASSWORD` left in your
   shell. For forms that ask for it again ("Your password"), it is
   `ui.password`. Each task writes to `$DERATE_CHECK_UI_OUT/<task>/`, or
   without it to a fresh `~/.cache/derate-ui/<task>-*`. A folder is reused
   only if an earlier run made it.
4. **A fresh bed lands on `/setup`.** Every `goto` reports `redirected` until
   setup is done. Do setup through the UI first, cloud-only so nothing loads on
   the GPU. Choose "I only want cloud models", then "Skip", "Skip — I will pick
   one later" and "Skip — just this machine".

## Learn the screen, then write the steps

There is no `data-testid` in this UI. Select by role and accessible name, as a
person would: `getByRole('button', { name: 'New key' })`, `getByRole('textbox', { name: 'Name' })`,
`getByRole('dialog', { name: 'New API key' })`. To get those names, scout
first:

```js
await runUiTask('scout', async (ui) => {
  await ui.goto({ dest: 'usage', sub: 'keys' })
  await ui.step('open the form', (p) => p.getByRole('button', { name: 'New key' }).click())
})
```

Then read `02-open-the-form.aria.yml` for the names and open the PNG. Add steps
one or two at a time and rerun: the bed is disposable.

URLs come from `src/state/routes.ts`. `ui.goto` takes a path or Route fields:

| Screen | `ui.goto(...)` |
|---|---|
| Dashboard, Models, Cluster, Chat, Apps | `'/dashboard'` `'/models'` `'/cluster'` `'/chat'` `'/apps'` |
| a model | `'/models/Qwen/Qwen3-4B'` |
| Usage panes | `{ dest: 'usage', sub: 'overview' \| 'requests' \| 'rate-limits' \| 'keys' }` |
| one key | `'/usage/keys/<key id>'` |
| Settings sections | `{ dest: 'settings', section: 'connection' \| 'nodes' \| 'providers' \| 'engines' \| 'admins' \| 'audit' \| ... }` |
| a sheet over a screen | `'/cluster?open=node:<id>'`, `'/dashboard?open=dep:<name>'` |

## The example: create a key, see it once, delete it

```js
import { runUiTask } from '<repo>/derate/core/frontend/src/check/uitask.mjs'

const name = `uitask-${Date.now()}` // unique: reruns don't collide
await runUiTask('create-key', async (ui) => {
  await ui.goto({ dest: 'usage', sub: 'keys' })
  await ui.step('open the new-key form', (p) => p.getByRole('button', { name: 'New key' }).click())
  await ui.step('fill and create', async (p) => {
    const form = p.getByRole('dialog', { name: 'New API key' })
    await form.getByRole('textbox', { name: 'Name' }).fill(name)
    await form.getByRole('combobox', { name: 'Expires after' }).selectOption('1 day')
    await form.getByRole('textbox', { name: 'Your password' }).fill(ui.password)
    await form.getByRole('button', { name: 'Create key' }).click()
    await p.locator('.card.reveal').waitFor() // the outcome, not a sleep
  })
  // "I saved it" goes to the key's own page: landOn asserts that.
  await ui.step('close the reveal', async (p) => {
    await p.getByRole('button', { name: 'I saved it' }).click()
    await p.locator('.card.reveal').waitFor({ state: 'detached' })
  }, { landOn: '/usage/keys/' })
  await ui.step('delete it', async (p) => {
    await p.getByRole('button', { name: 'Delete', exact: true }).click()
    await p.getByRole('button', { name: `Delete ${name}` }).click()
  })
  await ui.goto({ dest: 'usage', sub: 'keys' })
  await ui.step('it is gone from the list', async (p) => {
    if (await p.getByRole('link', { name }).count()) throw new Error(`${name} is still listed`)
  })
})
```

`ui` also has `page`, `context`, `origin`, `routes`, `out` and `look(label)`,
a step that only records. Use `look` after a wait whose result you want to see.

- **Steps run one at a time.** `await` each one; two at once is refused, and
  so is a second run while one is going. A step that has not finished after
  60 s (`stepMs`) fails.
- **Only the main page is read** for alerts, keys and blank screens. A popup's
  console errors and requests are still caught.
- **`confirm()` and `prompt()` are accepted** and listed as `dialog`
  (stopping a deployment and removing a node ask this way). Set
  `ui.dialogs = 'dismiss'` before a step to test Cancel, and set
  `ui.promptText` to answer a prompt.
- **One script may run several tasks.** `runUiTask` sets the exit code and
  returns; it never exits. Put clean-up in a task of its own after the real
  one, so it runs even when the real one failed:
  `await runUiTask('cleanup', async (ui) => { ... })`.
- **A writable run stays on its coordinator.** `goto` to another origin
  fails the step, and a write to another origin is `blocked`.

## Reading `report.md`

Each step is `ok`, `ERR` (it ran, with errors), `FAIL` (it threw), or `--`
(not run, because an earlier step threw).

| Kind | Fails? | Usually means; look at |
|---|---|---|
| `http` | yes | the coordinator answered 4xx/5xx; the body is quoted. Check the route in `serving/gateway/`, then `docker logs <bed>` |
| `uncaught` | yes | a throw nothing caught. There is no error boundary, so a render crash is this plus `blank` |
| `console` | yes | `console.error` from the app |
| `failed` | yes | no answer at all: refused, reset, CORS |
| `alert` | yes | a new `[role="alert"]` / `[data-tone="fault"]`, or one whose text changed, or `window.alert()`: the UI told the user something failed. The same error shown again is reported again; a banner that stays up is reported once |
| `blank`, `gone`, `redirected` | yes | empty `#root`; a sheet whose subject is gone (`[data-gone]`: "No longer in the cluster.", "… is no longer installed."); ended on another path than asked for (`/setup`, `/login`) |
| `secret` | yes | a `derate-` key on screen outside RevealModal (text, split across elements, a field, a `title`/`href`). Always a bug (`frontend/README.md`) |
| `blocked`, `leaked` | yes | a write the fences refused (any write in a read-only run, or a write to another origin); a write that reached a server in a read-only run anyway |
| `missing` | yes | an `expect` matched nothing |
| `faulttext` | no | new fault-coloured text outside any alert. Several action errors render only so: read every one. If it is the failure of your step, the step must throw, and the missing `role="alert"` is a finding to report |
| `revealed`, `offsite`, `dialog` | no | what RevealModal showed (a key or an app password, masked); another host's 4xx or unanswered request (HF avatars); a `confirm()`/`prompt()` the run answered |

- "(request sent during step N)" means the answer came after step N gave up
  waiting. "network still busy" means the screen never went idle (live
  telemetry); the step waited `settleMs` (5 s) and moved on. Errors that arrive
  after the last step are reported as one more step, `after the last step`.
- **`expect` is for an error that IS the outcome under test**, such as a
  planner refusal or a wrong password: `{ expect: [/alert: .*wrong password/] }`.
  It is an assertion. An `expect` that matches nothing fails the step, and
  one that would match any line (`/./`, `':'`, `'console'`) is refused. Never
  use it to quiet an error you did not set out to cause.
- **Planner and fit strings are compared verbatim**: quote them exactly as the
  report shows them, never paraphrased.

## Done means

- The run exits 0, or every failure in it is explained as a finding.
- Every step that claims an outcome waits for it on screen.
- You opened the PNGs, not only `report.md`.
- Every `expected` and `faulttext` line is accounted for in your answer.
- You say what was not exercised. For example: the session cookie is set by
  `POST /api/auth/login`, so the login form itself is not tested unless you
  `ui.context.clearCookies()` and drive `/login`.
- What you created is removed, by a clean-up task that runs even if the
  real one failed. The bed is torn down if you started it (`testbed.sh down`
  with the same `TESTBED_NAME`).

## Common mistakes

| Mistake | Instead |
|---|---|
| `waitForTimeout(2000)` | wait for the state: `getByText(...).waitFor()`, `waitFor({ state: 'detached' })`, `landOn` |
| A step that clicks and claims success | the watcher only sees errors; wait for the result or throw |
| Running against :8088 | a testbed on 18xxx; the helper refuses :8088 anyway |
| Treating a refused login, a missing browser or a refusal as "skipped" | it is a failure; fix the environment and rerun |
| Testing a stale bundle | `npm run build` after every UI change |
| Reporting PASS from `report.md` alone | open the screenshots |
| Leaving created keys, deployments or settings behind | delete them in the task, or tear the bed down |
| Printing the admin password or a key | `DERATE_CHECK_ADMIN_PASSWORD_FILE` and `ui.password`. Reports and aria trees have keys, the admin password, password fields and RevealModal's contents scrubbed, and those are masked in PNGs. Not scrubbed: a secret the run never saw as one, such as Settings → Add a node's install line with its enrollment token, or a provider key typed into a plain text field. Don't paste those files into a PR |

The proof that each kind is caught is `src/check/uitask.check.mjs`
(`npm run check -- uitask --strict`). If you change the helper, extend that
check.
