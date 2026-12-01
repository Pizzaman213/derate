# Hermes Agent

[Hermes Agent](https://github.com/NousResearch/hermes-agent) by Nous Research,
MIT licensed. One container, `nousresearch/hermes-agent:v0.23.5`, built for
arm64 and amd64.

- **What opens:** the Hermes web dashboard on `:9119` (chat, config, sessions,
  skills, logs). derate generates its login and shows the password once. The
  login is HTTP basic auth, which travels in the clear on plain http; Hermes
  has terminal tools, so on a shared LAN reach it over https (Tailscale) or
  from this machine only.
- **What it calls:** derate's own `/v1` at `http://127.0.0.1:<coordinator
  port>/v1`, with a key minted for it alone. The key reaches every model the
  cluster serves, so Hermes can switch models itself; the one picked on the
  Apps screen is its default.
- **What it needs:** a model that can call tools (a local deployment launched
  with a tool-call parser, or a provider model that supports tools) and at
  least 64,000 tokens of context. Hermes' own docs state both.
- **Where its data lives:** `/opt/data` in the named volume
  `derate-app-hermes-data`. Remove keeps it; Remove with "also delete data"
  does not.

`files/config.yaml` (Hermes' own `model.default`, `provider: custom`, `base_url`, `key_env`) and `files/env` are rewritten on every model change,
password reset and key renewal. Edits made to `config.yaml` from inside Hermes
survive until then; settings Hermes keeps elsewhere in `/opt/data` are never
touched.
