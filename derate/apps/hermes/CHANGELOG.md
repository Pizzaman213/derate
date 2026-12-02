# Changelog

## v0.23.5

- First entry in derate's catalog, tested against this cluster's `/v1` with a
  tool-calling model: install, dashboard login, chat, model change, password
  reset, key renewal and removal.
- derate writes the `model:` block of `config.yaml` (`provider: custom`,
  `default`, `base_url`, `key_env`, `context_length`); Hermes keeps it as written.
