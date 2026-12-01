# derate/apps

Apps that run **against** derate: each one is a Docker container on the
coordinator host that calls this cluster's `/v1` with a key minted for it
alone. The platform is `derate/core/`; this folder is data, and **adding an app
is adding a folder** -- no code, no UI change.

```
derate/apps/
  README.md          this file
  _template/         copy-me skeleton (never listed: "_" folders are skipped)
  hermes/
    app.yaml         the manifest
    files/           templates copied into the app's volume
    README.md        what it is, licence, tested version, model notes
```

There is a second catalog, for apps you add yourself: `<data dir>/apps/<id>/`
(on this box `/home/connor/derate-data/apps/`). Same format, kept across
upgrades and `git pull`, and written for you by **Apps -> Add app** on the
screen. A custom app with the same `id` as a built-in one replaces it, and the
card says so.

## app.yaml

| Key | Required | Meaning |
|---|---|---|
| `schema` | yes | `1` |
| `id` | yes | lowercase letters, digits, `-`; equals the folder name |
| `title` | yes | what the card and the Cluster tab call it |
| `image` | yes | pinned: `repo:tag` (not `latest`) or `repo@sha256:...`. `DERATE_APP_<ID>_IMAGE` overrides it |
| `ui.port` | yes | the port its web page listens on, opened as `http://<this host>:<port><path>` |
| `ui.path` | no | default `/` |
| `publisher`, `licence`, `homepage`, `blurb` | no | shown on the card |
| `arch` | no | the architectures the image is built for; a host outside the list cannot install it |
| `command` | no | arguments after the image, as a list |
| `data` | no | the one folder kept in the named volume `derate-app-<id>-data` |
| `env` | no | environment variables, name to string |
| `files` | no | path inside the container (relative to `data`) to a template: a path in this folder, or `{content: "..."}` inline |
| `ready` | no | `{path, status: [..]}` -- the HTTP answer that means "up". Default: any answer on `ui.port` |
| `needs` | no | `{tools: true, min_context: 64000}` -- what the model must support. An unfit model is refused with a sentence |
| `key` | no | `{rpm, max_concurrent, expiry_days}` for the app's key. Default 600 / 32 / 365 |
| `login` | no | `{user_env, password_env}`: derate generates a login, passes it in those variables and shows the password once |

### Placeholders

`{{base_url}}`, `{{api_key}}`, `{{model}}` and `{{context}}`, in `env` values,
`command` arguments and `files`. Nothing else is substituted and any other
`{{...}}` is refused. `base_url` is `http://127.0.0.1:<coordinator port>/v1`,
reachable because every app runs with `--network host`. `api_key` is the app's
own `derate-` key, which reaches every model `/v1` serves. `model` is the one
picked on the card. `context` is that model's advertised context length.

Most apps that speak to an OpenAI-compatible server need nothing but `env`:

```yaml
schema: 1
id: open-webui
title: Open WebUI
image: ghcr.io/open-webui/open-webui:v0.6.5
ui: { port: 3000 }
data: /app/backend/data
env:
  PORT: "3000"
  OPENAI_API_BASE_URL: "{{base_url}}"
  OPENAI_API_KEY: "{{api_key}}"
```

### What an app cannot ask for

There is no key for host mounts, `privileged`, devices, capabilities, the
Docker socket, ports or networks, and an unknown key is refused rather than
ignored. That is what makes a pasted or imported definition safe to load: the
most an app gets is its own named volume, the host's network (to reach `/v1`)
and its own key. It is still a container image of your choosing running on the
coordinator, so only add images you trust. Variable names may not start with
`DERATE_`; those are derate's own.

## Adding a built-in app

1. Copy `_template/` to `<id>/` and fill in `app.yaml`.
2. Check the image is published for arm64 (`docker manifest inspect <image>`)
   and run it once against `/v1` by hand.
3. Write `README.md`: licence, tested tag, model requirements.
4. `python3 -m pytest -q tests/unit/test_apps_catalog.py` loads every folder
   here and fails on the first rule it breaks.

Never copy an entry from another project's app store: Runtipi's is GPL-3.0 and
Umbrel's is unlicensed. Read them as a spec, write our own.
