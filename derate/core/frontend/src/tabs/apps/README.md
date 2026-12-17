# tabs/apps

`/apps`: one-click apps that run **against** this cluster's `/v1` -- each one a
container on the coordinator with a `derate-` key minted for it alone. The
catalog is data (`derate/apps/<id>/app.yaml` beside `derate/core/`, plus the
operator's own under `<data dir>/apps/`), and the server reads, merges and
judges it; this folder only draws the answer and sends the buttons.

| File | What it owns |
|---|---|
| `AppCard.tsx` | one app: icon (`AppIcon`), title, publisher, category and version pills, lamp; tags and links; the `ScreenshotStrip`; the sentence or every unfit model's reason; the About and recent-log disclosures |
| `AppPanels.tsx` | `AppAbout` -- the README and "What's new in vX" through `components/Markdown`, fetched the first time About opens -- and `AppLogs` (in the `.logbox` frame) |
| `AppFacts.tsx` | the card's rows: the model it starts (or started) on, the key link into `/usage/keys/<id>` and when it renews itself, login, address, image. No model picker |
| `AppActions.tsx` | Install (no model: the server picks) / Open / Start / Stop / Reset password (only when the server says `password_reset`) / Renew key now / Edit / Remove, the inline Remove confirmation, the server's refusal, and the one-time password reveal |
| `AppDefinitionDialog.tsx` | Add app and Edit definition, in `components/Dialog`: a form, a pasted `app.yaml`, or a link the coordinator fetches. Validate asks the server; Save writes `<data dir>/apps/<id>/app.yaml`; Delete confirms inline |
| `AppMedia.tsx` | the form's Media section: an icon with a preview, and every screenshot the SERVER lists (not the draft's list, which can omit a file) plus new ones, each with a caption, reordered with up/down. Nothing is sent until Save; refusals show on their own row |
| `AppForm.tsx`, `AppSourcePanes.tsx`, `ValidationResult.tsx` | the form's fields; the paste and import panes; what Validate found, as an `IssueList` (problems red, notes amber) |
| `apps.css` | the card and dialog styles, imported by `AppsTab` (the `setup.css` precedent); the Cluster block's `.wapps` stay in wiring.css |
| `apps.ts` | pure: `modelLine` and `keyLine` (the Model and Key rows); `categoriesPresent` and `filterApps` (the chips and the search box, which appears past six apps), `versionPill`; `viewOf(entry, picked)` -> the card's state, lamp, sentence and which buttons are live; `lampOf` (the one lamp, used by the card, the machine block and the node sheet); `openUrl`, `keyLine`, `errorLines` |
| `definition.ts` | pure: the form's own state <-> the server's `AppDraft` (category, tags, links, version and the kept screenshots' order and captions included). Numbers stay text until Validate, so a half-typed port is never coerced. The media half lives in `media.ts` |
| `media.ts` | pure: `mediaProblem` and `mediaHint` against the report's `media_limits` (the browser restates no number), `moveItem`, and `orderFor` -- the full order PUT, every file the server lists exactly once |
| `mediaSync.ts` | `runMediaPlan(state, api)`: the Save's media calls with the backend injected, every screenshot by FILE NAME -- icon, DELETE removed names (404 = already gone), PATCH changed captions, POST new files (the server names them), then one order PUT when the form's order differs. The returned state makes a retry send only what is left. Pinned by `mediaSync.check.mjs` |
| `apps.check.mjs`, `definition.check.mjs` | pin every card state and the form round trip |

**The server owns "busy".** Install is disabled by the server's `job.running`,
never by a local "I clicked" flag: an install is an image pull and a start,
minutes long, and a reload must show the truth. The card's local guard only
stops a double click while the request itself is in flight.

**No YAML parser here.** The server turns a draft into YAML and back
(`POST /api/apps/validate`), so the three ways into the dialog stay one
definition and the screen cannot disagree with the loader about what a file
means.

**The password goes through the ordinary scrubbed `req`.** `redact.ts`'s
`KEY_LIKE` matches whole field names, so `login.password_once` on install and
Reset password passes through intact; `apps.check.mjs` pins that, so a change
that started masking it fails a verifier rather than revealing `***`.
`RevealModal` shows it once. derate's own data never holds it, but it is not
unreadable: it lives in the app container's environment (`docker inspect`).

**Open never uses this page's host when another name exists.** Cookies are
per host, not per port, so on plain http `http://<this host>:<app port>/` would
receive the operator's session cookie. `apps.ts` `openUrl` swaps localhost and
127.0.0.1, or uses the coordinator's other identity (address or hostname); when
there is none it still opens, and the card says the sign-in goes with it.

**Apps show on the Cluster tab too**, on the coordinator's machine block
(`tabs/cluster/doc.ts` `apps`, drawn by `MachineApps` in `blocks/Containers.tsx`)
and in its node sheet (`inspectors/node/NodeApps.tsx`). Never as rows and never
with sockets: an app calls `/v1`, nothing is wired to it.

**Screenshots for a built-in app are captured, not drawn.**
`derate/core/frontend/scripts/app-shots.mjs --url <running app> --out <dir>
[--paths /,/chat] [--user U --password-env VAR]` writes `01-<slug>.png`... at
1440x900 with the Playwright Chromium the checks already use;
`python3 -m backend.serving.apps shots` shells out to it, so its flags are a
contract.

**The card does not pick a model.** Install sends no model; the server starts
the app on `start_model` (a local model before a provider's, then the longest
context) and answers 400 `no_model_fits` when nothing can run it -- the card
shows that case before anyone presses anything, listing every model's reason.
The model is changed inside the app afterwards: its key reaches every model
`/v1` serves. That key is the app's own and renews itself (`key_rotates_at`, a
few days before it would expire); a renewal replaces the container, for a few
seconds or as long as the app takes to start (OpenClaw: 90), and keeps the app's own settings, the model it chose included. "Renew
key now" does the same on demand. `PUT /api/apps/{id}/model` remains for
scripts; the card does not offer it.
