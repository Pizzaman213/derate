# tabs/apps

`/apps`: one-click apps that run **against** this cluster's `/v1` -- each one a
container on the coordinator with a `derate-` key minted for it alone. The
catalog is data (`derate/apps/<id>/app.yaml` beside `derate/core/`, plus the
operator's own under `<data dir>/apps/`), and the server reads, merges and
judges it; this folder only draws the answer and sends the buttons.

| File | What it owns |
|---|---|
| `AppCard.tsx` | one app: lamp and status, the sentence or every unfit model's reason, and the recent-log disclosure (in the `.logbox` frame) |
| `AppFacts.tsx` | the card's rows: the model picker (unfit models disabled), the key link into `/usage/keys/<id>`, login, address, image |
| `AppActions.tsx` | Install / Open / Use model / Start / Stop / Reset password / Renew key / Edit / Remove, the inline Remove confirmation, the server's refusal, and the one-time password reveal |
| `AppDefinitionDialog.tsx` | Add app and Edit definition, in `components/Dialog`: a form, a pasted `app.yaml`, or a link the coordinator fetches. Validate asks the server; Save writes `<data dir>/apps/<id>/app.yaml`; Delete confirms inline |
| `AppForm.tsx`, `AppSourcePanes.tsx`, `ValidationResult.tsx` | the form's fields; the paste and import panes; what Validate found, as an `IssueList` (problems red, notes amber) |
| `apps.css` | the card and dialog styles, imported by `AppsTab` (the `setup.css` precedent); the Cluster block's `.wapps` stay in derate.css |
| `apps.ts` | pure: `viewOf(entry, picked)` -> the card's state, lamp, sentence and which buttons are live; `lampOf` (the one lamp, used by the card, the machine block and the node sheet); `openUrl`, `keyLine`, `errorLines` |
| `definition.ts` | pure: the form's own state <-> the server's `AppDraft`. Numbers stay text until Validate, so a half-typed port is never coerced |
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
