"""The form's shape of a definition, and the YAML it becomes.

The screen edits a *draft* -- plain JSON with env rows and inline files -- and
never YAML, so the UI needs no YAML library and there is exactly one emitter
and one parser, both here. A draft is always validated by turning it into YAML
and reading that back through :func:`spec.parse_text`: the form cannot save
anything a hand-written file could not.
"""

from __future__ import annotations

from typing import Any

import yaml

from .spec import DEFAULT_EXPIRY_DAYS, DEFAULT_MAX_CONCURRENT, DEFAULT_RPM, PLACEHOLDERS, AppSpec, SpecError

ENV_KINDS = ("fixed", *sorted(PLACEHOLDERS))


def _env_row(name: str, value: str) -> dict[str, str]:
    stripped = value.strip()
    for kind in PLACEHOLDERS:
        if stripped == "{{" + kind + "}}":
            return {"name": name, "kind": kind, "value": ""}
    return {"name": name, "kind": "fixed", "value": value}


def from_spec(spec: AppSpec) -> dict[str, Any]:
    return {
        "id": spec.id,
        "title": spec.title,
        "publisher": spec.publisher,
        "licence": spec.licence,
        "homepage": spec.homepage,
        "blurb": spec.blurb,
        "image": spec.declared_image or spec.image,
        "arch": list(spec.arch),
        "ui_port": spec.ui_port,
        "ui_path": spec.ui_path,
        "data": spec.data,
        "command": list(spec.command),
        "env": [_env_row(n, v) for n, v in spec.env.items()],
        "needs": {"tools": spec.needs_tools, "min_context": spec.min_context},
        "login": (
            {"user_env": spec.login_user_env, "password_env": spec.login_password_env}
            if spec.has_login
            else None
        ),
        "files": [{"path": p, "content": c} for p, c in spec.files.items()],
        "ready": (
            {"path": spec.ready_path or spec.ui_path, "status": list(spec.ready_status)}
            if spec.ready_path or spec.ready_status
            else None
        ),
        "key": {
            "rpm": spec.key_rpm,
            "max_concurrent": spec.key_max_concurrent,
            "expiry_days": spec.key_expiry_days,
        },
    }


def defaults() -> dict[str, Any]:
    """What a new definition starts with on the form, from the same constants
    the parser falls back to -- the screen never restates them."""
    return {
        "ui_path": "/",
        "arch": ["arm64", "amd64"],
        "key": {
            "rpm": DEFAULT_RPM,
            "max_concurrent": DEFAULT_MAX_CONCURRENT,
            "expiry_days": DEFAULT_EXPIRY_DAYS,
        },
    }


def _text(d: dict, key: str) -> str:
    value = d.get(key)
    return value.strip() if isinstance(value, str) else ""


def to_yaml(draft: Any) -> str:
    """A draft as `app.yaml` text. Shape errors are :class:`SpecError`; the
    content is judged afterwards by parsing the text back."""
    if not isinstance(draft, dict):
        raise SpecError(["The draft must be an object."])
    problems: list[str] = []
    out: dict[str, Any] = {"schema": 1}
    for key in ("id", "title", "publisher", "licence", "homepage", "blurb", "image"):
        if _text(draft, key):
            out[key] = _text(draft, key)
    arch = draft.get("arch") or []
    if arch:
        out["arch"] = arch
    command = draft.get("command") or []
    if command:
        out["command"] = command
    ui: dict[str, Any] = {"port": draft.get("ui_port")}
    if _text(draft, "ui_path") and _text(draft, "ui_path") != "/":
        ui["path"] = _text(draft, "ui_path")
    out["ui"] = ui
    if _text(draft, "data"):
        out["data"] = _text(draft, "data")
    ready = draft.get("ready")
    if isinstance(ready, dict) and (ready.get("path") or ready.get("status")):
        out["ready"] = {k: ready[k] for k in ("path", "status") if ready.get(k)}
    needs = draft.get("needs") or {}
    if isinstance(needs, dict) and (needs.get("tools") or needs.get("min_context")):
        out["needs"] = {}
        if needs.get("tools"):
            out["needs"]["tools"] = True
        if needs.get("min_context"):
            out["needs"]["min_context"] = needs["min_context"]
    key = draft.get("key") or {}
    if isinstance(key, dict):
        trimmed = {
            k: key[k]
            for k, default in (
                ("rpm", DEFAULT_RPM),
                ("max_concurrent", DEFAULT_MAX_CONCURRENT),
                ("expiry_days", DEFAULT_EXPIRY_DAYS),
            )
            if key.get(k) not in (None, default)
        }
        if trimmed:
            out["key"] = trimmed
    login = draft.get("login")
    if isinstance(login, dict) and (login.get("user_env") or login.get("password_env")):
        out["login"] = {"user_env": login.get("user_env"), "password_env": login.get("password_env")}
    env_rows = draft.get("env") or []
    if not isinstance(env_rows, list):
        problems.append("`env` must be a list of rows.")
        env_rows = []
    env: dict[str, str] = {}
    for row in env_rows:
        if not isinstance(row, dict) or not _text(row, "name"):
            problems.append("Every environment row needs a name.")
            continue
        kind = row.get("kind", "fixed")
        if kind not in ENV_KINDS:
            problems.append(f"`{row['name']}` has kind {kind!r}; use one of {', '.join(ENV_KINDS)}.")
            continue
        value = row.get("value") if kind == "fixed" else "{{" + kind + "}}"
        env[_text(row, "name")] = value if isinstance(value, str) else ""
    if env:
        out["env"] = env
    files = draft.get("files") or []
    if not isinstance(files, list):
        problems.append("`files` must be a list.")
        files = []
    if files:
        out["files"] = {}
        for f in files:
            if not isinstance(f, dict) or not _text(f, "path") or not isinstance(f.get("content"), str):
                problems.append("Every file needs a path and its content.")
                continue
            out["files"][_text(f, "path")] = {"content": f["content"]}
    if problems:
        raise SpecError(problems)
    return yaml.safe_dump(out, sort_keys=False, allow_unicode=True, width=100)
