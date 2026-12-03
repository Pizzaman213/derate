# Changelog

## v0.13.5

- First entry in derate's catalog, tested against this cluster's `/v1`:
  install, admin login, chat, model change from the picker, key renewal and
  removal.
- The login is created from `WEBUI_ADMIN_*` once, at first start, so there is
  no Reset password; persistent config is off so a renewed key reaches it on
  every restart.
