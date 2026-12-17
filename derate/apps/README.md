# derate/apps

Apps that run **against** derate: each one is a Docker container on the
coordinator host that calls this cluster's `/v1` with a key minted for it
alone. The platform is `derate/core/`; this folder is data, and **adding an app
is adding a folder** -- no code, no UI change.

There is a second catalog for apps you add yourself: `<data dir>/apps/<id>/`
(on this box `/home/connor/derate-data/apps/`), the same format, kept across
upgrades, and written for you by **Apps -> Add app**. A custom app with the
same `id` as a built-in one replaces it, and the card says so.

## The package

```
derate/apps/<id>/
  app.yaml            the manifest -- every key is below
  README.md           the card's "About": what it is, what opens, what it needs
  CHANGELOG.md        "What's new": a `## <version>` section per tested version
  icon.png|icon.svg   square, 128-1024 px, <= 256 KiB (PNG, WebP, JPEG or SVG)
  screenshots/        1-6 images, 800-3840 px wide, <= 2400 tall, <= 1 MiB each
    01-dashboard.png
    02-chat.png
  files/              templates copied into the app's volume (optional)
```

Pictures and pages are found **by name**, so `app.yaml` carries no paths to
them; its `screenshots:` list orders and captions them (files it does not name
follow in filename order). The numbers live in `serving/apps/media.py` and the
Apps screen reads them from `GET /api/apps` (`media_limits`). Every image is checked from its own bytes -- a `.png` that is really an
SVG is refused -- and served by derate itself, same-origin, because the
page's `img-src` is `'self'`. A built-in app ships the README, the icon and at
least one screenshot; a custom app may leave them out and gets a monogram.

## app.yaml

| Key | Required | Meaning |
|---|---|---|
| `schema` | yes | `1` |
| `id` | yes | lowercase letters, digits, `-`; equals the folder name |
| `title` | yes | what the card and the Cluster tab call it |
| `image` | yes | pinned: `repo:tag` (not `latest`) or `repo@sha256:...`. `DERATE_APP_<ID>_IMAGE` overrides it |
| `ui.port` | yes | the port its web page listens on; `ui.path` defaults to `/` |
| `publisher`, `licence`, `blurb` | no | shown on the card |
| `category` | no | one of `agent`, `chat`, `workflow`, `search`, `coding`, `data`, `voice`, `other` (the default); the Apps filter |
| `tags` | no | up to 8 lowercase words, shown as pills |
| `links` | no | `homepage`, `docs`, `source` -- https only |
| `version` | no | `{tested: v1.2.3, date: 2026-11-28}`: the version of the app that was run, shown on the card. Usually the image tag |
| `screenshots` | no | `[{file: 01-x.png, caption: "..."}]`: captions, and an order that beats filename order. Quote a caption; a comma ends it otherwise |
| `arch` | no | what the image is built for; a host outside the list cannot install it |
| `command` | no | arguments after the image, as a list. `{{api_key}}` is refused here: a container's argv is readable by every user on the host |
| `data` | no | the one folder kept in the named volume `derate-app-<id>-data` |
| `env` | no | environment variables, name to string. Names may not start with `DERATE_` or `NVIDIA_` |
| `files` | no | path inside `data` to a template: a path in this folder, or `{content: "..."}` |
| `ready` | no | `{path, status: [..]}` -- the HTTP answer that means "up". Default: any answer |
| `needs` | no | `{tools: true, min_context: 64000}` -- what the model must support; an unfit model is refused with a sentence |
| `key` | no | `{rpm, max_concurrent, expiry_days}` for the app's own key. Default 600 / 32 / 30; derate renews it 3 days before it expires |
| `login` | no | `{user_env, password_env, reset: false}`: derate generates a login and shows the password once. `reset: false` says the app reads it only at its first start (Open WebUI), so derate offers no Reset password; default true |

### Placeholders

`{{base_url}}`, `{{api_key}}`, `{{model}}` and `{{context}}`, in `env` values,
`command` arguments (not `{{api_key}}`) and `files`. Nothing else is
substituted and any other `{{...}}` is refused. `base_url` is
`http://127.0.0.1:<coordinator port>/v1`, reachable because every app runs
with `--network host`. `api_key` is the app's own `derate-` key, which reaches
every model `/v1` serves.

### What derate does to your container

Each of these has surprised someone:

- **Files arrive owned by root**, mode 0644, and so does any parent folder that
  did not exist. An image that starts as another user can read them and not
  write them, or anything beside them in a new folder. Put such a file directly
  in `data`.
- **Every change is a hard kill and a new container** on the same volume: a key
  renewal, a new password, a model change (the API only; the card has none). An app that leaves a lock file must
  cope with finding it, and one that waits for the lock to expire spends that
  wait out of the 120 seconds below.
- **It has 120 seconds to answer `ready`**, every time (`READY_TIMEOUT_S`). A
  failed install is undone, except for its volume. A failed change leaves the
  new container there, with the error on the card.
- **Only `data` survives.** Anything the app writes elsewhere is gone at the
  next change, which is at the latest the renewal (day 27 by default).
- **The key changes every time.** An app that copies it into its own database
  on first start stops working then.
- **A file is rewritten only if it contains `{{api_key}}`**, except at a model
  change, which rewrites all of them. So an install that already exists gets a
  new `image`, `env` and `command` at its next renewal, and never gets a changed
  template that has no key in it.
- **An app that checks the address it is opened at** needs this machine's name.
  There is no placeholder for it, but Docker sets `HOSTNAME` to it on the host
  network, so `${HOSTNAME}` works in an app that expands variables itself.
- **`login` needs both variables.** For an app with a password and no user
  name, name an unused variable in `user_env` and say so in the README.

### What an app cannot ask for

No key for host mounts, `privileged`, devices, GPUs, capabilities, ports or
networks, and an unknown key is refused rather than ignored -- that is what
makes a pasted or imported definition safe to load. Every container also gets
`--cap-drop NET_RAW`, `no-new-privileges` and process and memory ceilings no
definition can lower. It is still an image of your choosing running on the
coordinator, so only add images you trust.

## Adding an app, as a developer

An agent does this with the skill `derate-add-app`
(`.omp/skills/derate-add-app/`), which adds whether a product fits at all and
what counts as proof.

Everything below runs the same code the coordinator runs, so what passes here
passes there. From the repo root, with `PYTHONPATH=derate/core`:

1. **Scaffold.** `python3 -m backend.serving.apps new <id> --title "Name"`
   copies `_template/` to `derate/apps/<id>/` and prints the checklist.
2. **Fill in `app.yaml`.** Start from the image's own docs: which port its page
   is on, which variables point it at an OpenAI-compatible server. Most apps
   need only `env` with `{{base_url}}` and `{{api_key}}`.
3. **See what it will get.** `python3 -m backend.serving.apps render <id>
   --model <a served model>` prints the env, command and files the container
   would receive, with a placeholder key. Its context (8192, or `min_context`)
   and port (8080) are stand-ins too.
4. **Check.** `python3 -m backend.serving.apps check <id> --image` runs the
   parser and media rules and asks the registry whether the tag exists for
   arm64 (a DGX Spark is arm64). It lists every problem at once and exits
   non-zero until the folder is clean.
5. **Run it for real** on a throwaway coordinator, never the live one:
   ```bash
   DERATE_ROLE=coordinator DERATE_PORT=18290 DERATE_AGENT_PORT=18291 \
   DERATE_AUTO_ADOPT_CONTAINERS=0 DERATE_AUTO_ADOPT_RUNTIMES=0 \
   DERATE_DATA_DIR=/tmp/apps-try DERATE_UI_DIR=$PWD/derate/core/frontend/dist \
   PYTHONPATH=derate/core python3 -m backend.node
   ```
   then install it from `http://localhost:18290/apps` against a model that
   fits, open it, and use it.
   **Every derate on a machine shares one docker**, so this coordinator also
   lists the live one's apps, and Stop and Remove there act on the real
   containers. Touch only the app you installed.
6. **Screenshots** from that running copy:
   `python3 -m backend.serving.apps shots <id> --url http://127.0.0.1:<port>/ --paths /,/settings`
   (add `--user derate --password-env APP_PASSWORD` when it has a login).
   Name and caption them in `app.yaml` under `screenshots:`.
7. **README, icon, CHANGELOG.** The README is the card's About: what opens,
   what the model needs, where data lives, the licence and where the icon came
   from. Use the publisher's icon only when their licence allows it.
8. **`check` again, then open a PR.** `tests/unit/test_apps_catalog.py` loads
   every folder here and fails on the first rule one breaks.

Never copy an entry from another project's app store: Runtipi's is GPL-3.0 and
Umbrel's is unlicensed. Read them as a spec and write our own. Screenshots are
your own captures, not the publisher's marketing images.
