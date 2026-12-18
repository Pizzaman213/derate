# serving/apps

Apps that run **against** `/v1`: anything with an OpenAI-compatible client. The definitions are data in
`derate/apps/<id>/app.yaml` (built in) and `data_dir()/apps/<id>/app.yaml` (the
operator's own); this package reads them, runs them as sibling Docker
containers on the coordinator host, and gives each one a key of its own.
`derate/apps/README.md` is the format, and the skill `derate-add-app` is how one
is added and proved.

| File | Owns |
|---|---|
| `spec.py` | `AppSpec`, the parser (one function per section) and every refusal. The format is the sandbox |
| `catalog.py` | where definitions live, and how built-in and custom merge |
| `render.py` | placeholder substitution and the tar `docker cp` reads |
| `docker.py` | every docker call, through one injectable runner, and the confinement every container gets |
| `fitness.py` | whether a served model can run an app, as a sentence |
| `draft.py` | the form's JSON shape of a definition, the YAML it becomes, and the form's defaults |
| `login.py` | the generated dashboard login: `LOGIN_USER`, a new one, and whether a recreate may replace it (`login.reset`) |
| `definitions.py` | the Add app form's work: validate, import, read, save, delete |
| `ownership.py` | whose app a container is: this derate's `apps.json` says, and every action refuses without a record |
| `store.py` | `apps.json` (installed apps) and the custom definition folder |
| `importer.py` | fetching a definition from a URL, and checking a registry host, without becoming a proxy into the LAN |
| `media.py` | an app's icon, screenshots, README and CHANGELOG: found by name, checked from their bytes, dimensions read from their own headers |
| `pictures.py` | serving those pictures and pages, and taking uploads for a custom app |
| `cli.py`, `__main__.py` | `python3 -m backend.serving.apps new / check / render / shots` -- the developer's loop, over this same code |
| `errors.py` | `AppError`, the one refusal every module raises |
| `manager.py` | `AppManager`: jobs and lifecycle, the one object `gateway/apps_api.py` calls |

## Rules that are not style

**A container is ours only if this derate's own install made it.** Containers are
named by app, so two derates on one machine see the same ones, and a test
coordinator's Stop and Remove could reach the operator's live Hermes and its data
volume. Ours means a record in `apps.json` whose stamp the container carries
(`io.derate.app.install`). A container without a stamp is claimed only by a
record from before stamps. Anything
else refuses every action and the logs with `not_ours`, has no actions on its
card, and is left off the Cluster tab. The one exception is a record whose own
container is gone: Remove then drops that record and its key and leaves the
other derate's app alone.

One case this cannot tell apart: a coordinator started on a **copy** of another's
data dir has the same records and the same stamps, so it manages the live apps.
Never copy `apps.json` into a test data dir.

**An install never removes a container, and undoes only its own.** A pull takes
minutes, and another derate can take the name meanwhile; docker then refuses the
second `create`. If undoing fails, the record stays, so Remove still works.

**An `apps.json` that cannot be read is an error, not an empty list.** Read as
empty it disowned every installed app, and the next write lost the records.

**The format is the sandbox.** There is no key for a host mount, a device, a
capability, `privileged`, ports or networks, and an unknown key is refused,
never ignored. That is the whole reason a definition someone pasted or
imported can be loaded at all. Adding a key to `AppSpec` is adding a power to
every definition anyone can paste; the compose-shaped ones are listed in
`REFUSED_KEYS` with the reason, so "unknown key" never reads like a typo.

**The key reaches every model, and nothing writes its secret down.** An app
key is minted with `allowed_models=None` -- every name `/v1` exposes, now and
later -- and the spec's rpm and concurrency, because the 120 rpm / 16 in
flight every other key gets is a chat's budget, not an agent's. The secret
lives in the job's memory and then in the app's container and volume; the
keys store keeps a sha256 as it does for every key, and `apps.json` keeps the
key id. The dashboard password follows the same rule: generated, returned once
as `login.password_once`, passed to the container, and read back from the
container's own environment when a recreate has to carry it over.

**An app's variables never touch the docker CLI.** They go to `docker create
--env-file /dev/stdin`: not argv, where `ps` reads the key, and not the CLI's own
environment, where a definition naming `DOCKER_HOST`, `PATH` or `LD_PRELOAD`
would steer the process that holds the secrets (found by the security review,
2026-11-30: a pasted definition could point the CLI at another daemon and hand
it the key). `{{api_key}}` is refused in `command` for the same reason: a
container's argv is a host process's argv.

**Every container gets the same floor of confinement** (`docker.HARDENING`):
no `NET_RAW` -- on the host network it would let an image capture every packet
on the machine's interfaces, `/v1` bearer keys and session cookies included --
`no-new-privileges`, 4096 processes and 16 GiB of memory, so an app cannot
starve the models that share the box's memory. No definition can lower it.

**On plain http an app's port sees the operator's session cookie.** Cookies
are scoped by host, not port, so `http://<host>:9119` receives
`derate_session` for `http://<host>:8088`. The screen opens apps on a different
host string where it knows one (`localhost` <-> `127.0.0.1`, a node's name vs
its address) and says so where it does not; https (Tailscale) ends it. Install
only images you trust: host networking also means an app reaches the LAN and
every port on this machine.

**Checking an image never reaches inside.** Validate asks a registry whether
an image exists only when the registry host resolves to public addresses
(`importer.registry_refusal`); a private one is noted, never contacted, and a
registry's error text is never echoed.

**The key rotates itself, and the model is the app's.** An app key lives
`key.expiry_days` (30 by default) and `AppManager.rotate_due` -- a pass at
startup and hourly after -- renews it `ROTATE_BEFORE_S` (3 days) before it
runs out: the SAME key id with a new secret and a new expiry
(`KeyService.renew_key`), so the app's usage stays one history on the Usage
screen and in its panel, and the container is recreated on the same volume. A
key an operator DELETED or DISABLED is left alone by the background pass --
that is how an app is cut off, and rotation never routes around it; only
"Renew key now" replaces a deleted one. Every key change is audited
(`appkeys.py`: KEY_CREATED, KEY_ROTATED, KEY_DELETED). A rotation rewrites only the files that carry `{{api_key}}`, so a
default model the operator changed inside the app survives it. Install needs
no model: `fitness.best` seeds the first default (a local model before a
provider's, then the longest context) and the app itself is where it changes.

**Every change is a recreate.** Install, a model change, a password reset and
a key renewal all pull, set a key secret, render, recreate on the same volume
and wait for the page. One path means one place the secret is handled. A model
change therefore rotates the key's secret (id, history and limits stay); a
renewal mints a new key, because rotation cannot move an expiry.

**Apps live on the coordinator, on the host network.** `--network host` is how
`http://127.0.0.1:<gateway port>/v1` reaches the gateway from inside the
container, and `127.0.0.1:<port>` is a plain host that `authz.host_is_valid`
accepts. Containers are named `derate-app-<id>` and labelled `io.derate.app`;
`models/deploy/reap.py` judges only what the node agents list under the
launcher's `io.derate.workload` label, so nothing reaps them.

**A failed install leaves nothing but the volume.** Any step after the key is
minted that fails removes the container, deletes the key and drops the record.
The volume stays because it may hold a previous install's data.

**Pictures are checked from their bytes and served by derate.** The page's
`img-src` is `'self'`, so an app's icon and screenshots come from
`/api/apps/<id>/icon` and `/screenshots/<n>`, never from the publisher. Each
file is sniffed (`providers/catalog/logos.py::sniff`) and its dimensions read
from its own header; a name that disagrees with the bytes is refused. The URL
carries the content hash (`?v=`), which is what makes the year-long immutable
cache safe. SVG is allowed for the icon only and goes out under `CSP_SVG`.
Uploads are custom apps only: a built-in app's pictures change through a PR.

## Rules that used to live in `CLAUDE.md`

Each paragraph here was a rule in the root `CLAUDE.md` until 2026-12-08. It was moved,
word for word, because it only matters while you are editing this package.
Dates and measurements in it are from when it was written.

**An app is a definition, and the definition is the sandbox.** Apps
(`/apps`) are containers on the coordinator that call `/v1` with a key of
their own, which reaches every model (`allowed_models=None`), lives 30 days
and is renewed by derate 3 days before it expires (`AppManager.rotate_due`):
same key id, new secret, new expiry (`KeyService.renew_key`), so its usage is
one history; a rotation rewrites only the files that carry the key, and a key
an operator disabled is never renewed around. Install picks the
starting model (`fitness.best`); the operator changes it inside the app. Built-in ones
are folders in `derate/apps/`; the operator's own are the same format under
`data_dir()/apps`, written by the Add app form, and a custom id replaces a
built-in one. Every container runs with `--network host`, `--cap-drop NET_RAW`,
`no-new-privileges` and process/memory ceilings no definition can lower, and
an app's variables reach it through `--env-file /dev/stdin`, never through the
docker CLI's own environment, where `DOCKER_HOST` would redirect the process
holding the key. On plain http an app's port receives the operator's session
cookie (cookies are per host, not per port), which is why the screen opens apps
on a different host string and why only trusted images belong here. `serving/apps/spec.py` refuses any key the format does not have
-- there is no way to ask for a host mount, a device, `privileged` or a
network -- and that refusal is what makes a pasted or URL-imported definition
safe to load; `importer.py` fetches https only, from public addresses it has
resolved and pinned, with no redirects. Adding a key to the format is adding a
power to every definition anyone can paste. `tests/unit/test_apps_catalog.py`
loads every folder in `derate/apps/` and fails on the first rule it breaks; a
built-in app ships a README, an icon and at least one screenshot.
`python3 -m backend.serving.apps new|check|render|shots` is the developer's
loop over the same code, and `derate/apps/README.md` is the guide.
