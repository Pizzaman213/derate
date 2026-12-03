"""An app definition: `app.yaml`, read and refused here.

The format is the sandbox. It has no key for a host mount, a device, a
capability, `privileged`, ports or networks, and an unknown key is refused
rather than ignored -- that is what lets a definition someone pasted or
imported be loaded at all. Everything an app can be given is in
:class:`AppSpec`; anything else is a sentence in :class:`SpecError`.

Parsing is one small function per section, each appending its own sentences
to one list, so a new key is reviewed where it lands and every problem in a
definition is reported at once. Where the definitions live and how the two
catalogs merge is ``catalog.py``.
"""

from __future__ import annotations

import functools
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from backend.contracts.auth import KEY_EXPIRY_DAYS

SCHEMA = 1
#: One cap for every definition-sized thing: an app.yaml, an inline or
#: on-disk template, a pasted or fetched definition.
MAX_DEFINITION_BYTES = 64 * 1024
#: The only names ``{{...}}`` may hold. Anything else is refused at load, so a
#: typo is a sentence on screen rather than a literal ``{{modle}}`` in a config.
PLACEHOLDERS = frozenset({"model", "base_url", "api_key", "context"})
#: Placeholders that are secrets. A container's command line is a host process's
#: argv, readable by any local user in `ps`, so these never go in ``command``.
SECRET_PLACEHOLDERS = frozenset({"api_key"})
PLACEHOLDER_RE = re.compile(r"\{\{\s*([^}]*?)\s*\}\}")

ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,38}[a-z0-9]$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
#: A path segment, dot-files included; "." and ".." are refused by name.
SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
URL_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/%-]{0,199}$")
ARCHES = frozenset({"arm64", "amd64"})

#: The order the Apps screen's filter shows them in; "other" is last on purpose.
CATEGORIES = ("agent", "chat", "workflow", "search", "coding", "data", "voice", "other")
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
MAX_TAGS = 8
LINK_KEYS = ("homepage", "docs", "source")
VERSION_RE = re.compile(r"^[A-Za-z0-9._+-]{1,40}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_SCREENSHOTS = 6
CAPTION_MAX = 160
#: C0, DEL, C1 (0x9b is an 8-bit CSI) and the bidi overrides and isolates:
#: nothing a one-line caption needs, all things a terminal or a reader obeys.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
#: A lone surrogate is not text: JSON and YAML escapes can produce one, and the
#: listing that later tries to encode it as UTF-8 fails for every app.
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def text_problem(value: str) -> str | None:
    """Why *value* cannot be one line of displayed text, or None."""
    if _SURROGATE.search(value):
        return "has a character that is not valid text"
    if _CONTROL.search(value):
        return "has a control character; it must be one line of plain text"
    return None


def _strings(value: Any, where: str = ""):
    """Every string in a parsed definition, keys included, with where it is."""
    if isinstance(value, str):
        yield where or "the definition", value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k, where or "a key")
            yield from _strings(v, f"{where}.{k}" if where else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _strings(v, f"{where}[{i}]")


def caption_problem(caption: str) -> str | None:
    """Why *caption* cannot be a screenshot's caption, or None. One line of
    plain text: no control characters, so a caption can never carry a
    terminal escape or break the YAML line it is written into."""
    if not isinstance(caption, str):
        return "A caption must be text."
    if len(caption) > CAPTION_MAX:
        return f"A caption is at most {CAPTION_MAX} characters."
    problem = text_problem(caption)
    return f"A caption {problem}." if problem else None

DEFAULT_RPM = 600
DEFAULT_MAX_CONCURRENT = 32
#: An app key lives a month and is renewed by derate before it runs out
#: (manager.ROTATE_BEFORE_S), so a leaked one is good for weeks, not a year.
DEFAULT_EXPIRY_DAYS = 30

#: Keys a docker-compose habit reaches for. Each is refused with the reason,
#: because "unknown key" alone reads like a typo when it is a decision.
_HOST_FOLDER = "an app gets one named volume (`data`) and never a host folder"
_HOST_NETWORK = "every app runs on the host network so it can reach /v1; no other network is offered"
REFUSED_KEYS = {
    "volumes": _HOST_FOLDER,
    "mounts": _HOST_FOLDER,
    "privileged": "an app never runs privileged",
    "devices": "an app is never given a device",
    "gpus": "an app is never given a GPU; the models it calls already have them",
    "cap_add": "an app is never given extra capabilities",
    "security_opt": "an app keeps Docker's default security profile",
    "network": _HOST_NETWORK,
    "network_mode": _HOST_NETWORK,
    "networks": _HOST_NETWORK,
    "ports": "an app listens on `ui.port` directly; nothing is published",
    "user": "an app runs as its image's own user",
    "pid": "an app never shares the host's process namespace",
    "ipc": "an app never shares the host's IPC namespace",
    "entrypoint": "set `command` instead; the image's entrypoint is kept",
}

_TOP_KEYS = frozenset(
    {
        "schema", "id", "title", "publisher", "licence", "blurb", "image",
        "arch", "command", "data", "ui", "ready", "needs", "key", "login", "env", "files",
        "category", "tags", "links", "version", "screenshots",
    }
)


@functools.lru_cache(maxsize=1)
def reserved_ports() -> frozenset[int]:
    """Ports derate itself listens on, read from the modules that own them,
    plus the window deployments are placed in. An app on one of them would be
    a fight for the port at the next launch or measurement. The gateway's own
    port is a runtime setting, so the manager adds it; it is not here."""
    import inspect
    from urllib.parse import urlsplit

    from backend.cluster.links.collective import DEFAULT_PORT as NCCL_PORT
    from backend.cluster.links.measure import IB_SERVER_PORT, IPERF_PORT
    from backend.cluster.links.probe_server import DEFAULT_PROBE_PORT
    from backend.cluster.registry.config import DEFAULT_AGENT_PORT
    from backend.models.deploy.manager import DeploymentManager
    from backend.models.deploy.sparkrun import SparkrunAdapter
    from backend.serving.providers.config import CHATGPT_REDIRECT_URI

    base = inspect.signature(SparkrunAdapter.__init__).parameters["base_port"].default
    fixed = {
        DEFAULT_AGENT_PORT, DEFAULT_PROBE_PORT, NCCL_PORT, IB_SERVER_PORT, IPERF_PORT,
        urlsplit(CHATGPT_REDIRECT_URI).port,
    }
    return frozenset(p for p in fixed if p) | frozenset(range(base, base + DeploymentManager._PORT_SEARCH))


class SpecError(ValueError):
    """A definition that cannot be loaded. ``problems`` is one sentence each."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class AppSpec:
    id: str
    title: str
    image: str
    ui_port: int
    ui_path: str = "/"
    publisher: str = ""
    licence: str = ""
    blurb: str = ""
    category: str = "other"
    tags: tuple[str, ...] = ()
    #: homepage / docs / source -> an https URL; absent keys are absent.
    links: dict[str, str] = field(default_factory=dict)
    version_tested: str | None = None
    version_date: str | None = None
    #: Screenshot file name -> caption, in the order the manifest lists them.
    #: Files it does not name follow in filename order, uncaptioned.
    screenshot_captions: dict[str, str] = field(default_factory=dict)
    arch: tuple[str, ...] = ()
    command: tuple[str, ...] = ()
    data: str | None = None
    ready_path: str | None = None
    ready_status: tuple[int, ...] = ()
    needs_tools: bool = False
    min_context: int = 0
    key_rpm: int = DEFAULT_RPM
    key_max_concurrent: int = DEFAULT_MAX_CONCURRENT
    key_expiry_days: int = DEFAULT_EXPIRY_DAYS
    login_user_env: str | None = None
    login_password_env: str | None = None
    #: False: the app reads the login only at its first start (Open WebUI's
    #: WEBUI_ADMIN_*), so derate can never change the password and offers no reset.
    login_reset: bool = True
    env: dict[str, str] = field(default_factory=dict)
    #: Path inside ``data`` -> template text, already read from disk.
    files: dict[str, str] = field(default_factory=dict)
    source: str = "builtin"
    #: True when a custom definition replaced a built-in one with this id.
    overrides: bool = False
    #: The image the manifest names, before any DERATE_APP_<ID>_IMAGE override.
    declared_image: str = ""

    @property
    def container(self) -> str:
        return f"derate-app-{self.id}"

    @property
    def volume(self) -> str:
        return f"derate-app-{self.id}-data"

    @property
    def has_login(self) -> bool:
        return bool(self.login_user_env and self.login_password_env)

    def placeholders(self) -> set[str]:
        """Every placeholder the definition uses, wherever it appears."""
        texts = [*self.env.values(), *self.command, *self.files.values()]
        return set().union(*(placeholders_in(t) for t in texts))


def placeholders_in(text: str) -> set[str]:
    """The placeholder names one template uses."""
    return {m.group(1) for m in PLACEHOLDER_RE.finditer(text)}


def image_override_var(app_id: str) -> str:
    return f"DERATE_APP_{app_id.upper().replace('-', '_')}_IMAGE"


def image_is_pinned(image: str) -> bool:
    if "@sha256:" in image:
        return True
    last = image.rsplit("/", 1)[-1]
    if ":" not in last:
        return False
    tag = last.rsplit(":", 1)[1]
    return bool(tag) and tag != "latest"


def clean_path(value: str, *, absolute: bool) -> str | None:
    """*value* if it is a plain path -- every segment ordinary, none "." or
    ".." -- else None. Absolute for a folder in the container, relative for a
    file inside it."""
    if not isinstance(value, str) or len(value) > 200 or value.startswith("/") != absolute:
        return None
    parts = value.strip("/").split("/")
    if not parts or parts == [""]:
        return None
    if any(p in ("", ".", "..") or not SEGMENT_RE.match(p) for p in parts):
        return None
    return ("/" if absolute else "") + "/".join(parts)


# -- small readers ------------------------------------------------------------


class _Reader:
    """One definition's raw mapping plus the sentences found so far."""

    def __init__(self, raw: dict) -> None:
        self.raw = raw
        self.problems: list[str] = []

    def add(self, sentence: str) -> None:
        self.problems.append(sentence)

    def text(self, key: str, *, required: bool = False, limit: int = 200) -> str:
        value = self.raw.get(key)
        if value is None:
            if required:
                self.add(f"`{key}` is required.")
            return ""
        if not isinstance(value, str) or not value.strip():
            self.add(f"`{key}` must be a non-empty string.")
            return ""
        value = value.strip()
        if len(value) > limit:
            self.add(f"`{key}` must be at most {limit} characters.")
        problem = text_problem(value)
        if problem:
            self.add(f"`{key}` {problem}.")
        return value

    def whole(self, value: Any, where: str, *, low: int, high: int) -> int | None:
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            self.add(f"`{where}` must be a whole number from {low} to {high}.")
            return None
        return value

    def mapping(self, key: str, allowed: set[str]) -> dict:
        value = self.raw.get(key)
        if value is None:
            return {}
        if not isinstance(value, dict):
            self.add(f"`{key}` must be a mapping.")
            return {}
        for k in sorted(set(value) - allowed, key=str):
            self.add(f"`{key}.{k}` is not a key this format has; it takes {', '.join(sorted(allowed))}.")
        return value

    def placeholders(self, text: str, where: str, *, secrets_allowed: bool = True) -> None:
        names = {m.group(1) for m in PLACEHOLDER_RE.finditer(text)}
        for name in sorted(names - PLACEHOLDERS):
            self.add(
                f"{where} uses {{{{{name}}}}}, which is not a placeholder; the ones that exist are "
                + ", ".join(f"{{{{{p}}}}}" for p in sorted(PLACEHOLDERS))
                + "."
            )
        if not secrets_allowed:
            for name in sorted(names & SECRET_PLACEHOLDERS):
                self.add(
                    f"{where} uses {{{{{name}}}}}; a container's command line is readable by every "
                    "user on the host, so pass it through `env` or `files` instead."
                )


# -- one function per section -------------------------------------------------


def _top_keys(r: _Reader) -> None:
    for key in sorted(set(r.raw) - _TOP_KEYS, key=str):
        reason = REFUSED_KEYS.get(key)
        r.add(f"`{key}` is refused: {reason}." if reason else f"`{key}` is not a key this format has.")
    if r.raw.get("schema") != SCHEMA:
        r.add(f"`schema` must be {SCHEMA}.")


def _identity(r: _Reader, folder: Path | None) -> tuple[str, str]:
    app_id = r.text("id", required=True, limit=40)
    if app_id and not ID_RE.match(app_id):
        r.add("`id` must be 2-40 lowercase letters, digits and \"-\", starting with a letter.")
    if folder is not None and app_id and folder.name != app_id:
        r.add(f"`id` is {app_id!r} but the folder is {folder.name!r}; they must match.")
    return app_id, r.text("title", required=True, limit=80)


def _image(r: _Reader) -> str:
    image = r.text("image", required=True, limit=300)
    if image and (any(c.isspace() for c in image) or image.startswith("-")):
        r.add("`image` is not an image reference.")
    elif image and not image_is_pinned(image):
        r.add(f"`image` {image!r} is not pinned; name a version tag or a @sha256 digest, never latest.")
    return image


def _ui(r: _Reader) -> tuple[int | None, str]:
    if "ui" not in r.raw:
        r.add("`ui.port` is required.")
        return None, "/"
    ui = r.mapping("ui", {"port", "path"})
    port = r.whole(ui.get("port"), "ui.port", low=1024, high=65535)
    if port is not None and port in reserved_ports():
        r.add(f"`ui.port` {port} is one derate itself uses; pick another.")
    path = ui.get("path", "/")
    if not isinstance(path, str) or not URL_PATH_RE.match(path):
        r.add("`ui.path` must be a URL path starting with \"/\".")
        path = "/"
    return port, path


def _arch(r: _Reader) -> tuple[str, ...]:
    raw = r.raw.get("arch", [])
    if not isinstance(raw, list) or not all(isinstance(a, str) for a in raw):
        r.add("`arch` must be a list such as [arm64, amd64].")
        return ()
    unknown = sorted(set(raw) - ARCHES)
    if unknown:
        r.add(f"`arch` names {', '.join(unknown)}; use arm64 and/or amd64.")
    return tuple(a for a in raw if a in ARCHES)


def _command(r: _Reader) -> tuple[str, ...]:
    raw = r.raw.get("command", [])
    if not isinstance(raw, list) or not all(isinstance(a, str) for a in raw):
        r.add("`command` must be a list of strings.")
        return ()
    for i, arg in enumerate(raw):
        r.placeholders(arg, f"`command[{i}]`", secrets_allowed=False)
    return tuple(raw)


def _data(r: _Reader) -> str | None:
    if r.raw.get("data") is None:
        return None
    data = clean_path(r.raw["data"], absolute=True)
    if data is None:
        r.add("`data` must be an absolute folder inside the container, such as /data, with no . or .. in it.")
    return data


def _ready(r: _Reader) -> tuple[str | None, tuple[int, ...]]:
    ready = r.mapping("ready", {"path", "status"})
    path = ready.get("path")
    if path is not None and (not isinstance(path, str) or not URL_PATH_RE.match(path)):
        r.add("`ready.path` must be a URL path starting with \"/\".")
        path = None
    status = ready.get("status", [])
    if not isinstance(status, list) or not all(
        isinstance(s, int) and not isinstance(s, bool) and 100 <= s <= 599 for s in status
    ):
        r.add("`ready.status` must be a list of HTTP status codes.")
        status = []
    return path, tuple(status)


def _needs(r: _Reader) -> tuple[bool, int]:
    needs = r.mapping("needs", {"tools", "min_context"})
    tools = needs.get("tools", False)
    if not isinstance(tools, bool):
        r.add("`needs.tools` must be true or false.")
        tools = False
    context = 0
    if "min_context" in needs:
        context = r.whole(needs["min_context"], "needs.min_context", low=1, high=10_000_000) or 0
    return tools, context


def _key(r: _Reader) -> tuple[int, int, int]:
    key = r.mapping("key", {"rpm", "max_concurrent", "expiry_days"})
    rpm = r.whole(key.get("rpm", DEFAULT_RPM), "key.rpm", low=1, high=100_000) or DEFAULT_RPM
    conc = (
        r.whole(key.get("max_concurrent", DEFAULT_MAX_CONCURRENT), "key.max_concurrent", low=1, high=1024)
        or DEFAULT_MAX_CONCURRENT
    )
    expiry = key.get("expiry_days", DEFAULT_EXPIRY_DAYS)
    if isinstance(expiry, bool) or expiry not in KEY_EXPIRY_DAYS:
        r.add(f"`key.expiry_days` must be one of {', '.join(map(str, KEY_EXPIRY_DAYS))}.")
        expiry = DEFAULT_EXPIRY_DAYS
    return rpm, conc, expiry


def _login_and_env(r: _Reader) -> tuple[str | None, str | None, bool, dict[str, str]]:
    login = r.mapping("login", {"user_env", "password_env", "reset"})
    user_env = login.get("user_env") if login else None
    password_env = login.get("password_env") if login else None
    if login and not (isinstance(user_env, str) and isinstance(password_env, str)):
        r.add("`login` needs both `user_env` and `password_env`.")
        user_env = password_env = None
    reset = login.get("reset", True) if login else True
    if not isinstance(reset, bool):
        r.add("`login.reset` must be true or false.")
        reset = True
    raw = r.raw.get("env", {}) or {}
    env: dict[str, str] = {}
    if not isinstance(raw, dict):
        r.add("`env` must be a mapping of name to value.")
        raw = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not ENV_NAME_RE.match(name):
            r.add(f"`env` has {name!r}, which is not a variable name.")
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            r.add(f"`env.{name}` must be a string; quote it.")
            continue
        value = str(value)
        # Each variable is one line of the env file docker reads.
        if any(c in value for c in "\n\r\0"):
            r.add(f"`env.{name}` must be one line.")
            continue
        env[name] = value
        r.placeholders(value, f"`env.{name}`")
    for name in [*env, user_env, password_env]:
        if isinstance(name, str):
            if not ENV_NAME_RE.match(name):
                r.add(f"{name!r} is not a variable name.")
            elif name.upper().startswith("DERATE_"):
                r.add(f"`{name}` starts with DERATE_, which is derate's own; rename it.")
            elif name.upper().startswith("NVIDIA_"):
                # On a host whose default runtime is nvidia these hand over the
                # GPU the format refuses as `gpus`.
                r.add(f"`{name}` is refused: an app is never given a GPU; the models it calls already have them.")
    if (user_env and user_env in env) or (password_env and password_env in env):
        r.add("`login` names a variable `env` also sets; derate sets it.")
    return user_env, password_env, reset, env


def _template(r: _Reader, folder: Path | None, source: Any, dest: str) -> str | None:
    if isinstance(source, dict):
        content = source.get("content")
        if set(source) - {"content"} or not isinstance(content, str):
            r.add(f"`files.{dest}` must be a path in the app folder or {{content: \"...\"}}.")
            return None
        if len(content.encode("utf-8")) > MAX_DEFINITION_BYTES:
            r.add(f"`files.{dest}` is larger than 64 KiB.")
            return None
        return content
    if not isinstance(source, str) or not source.strip():
        r.add(f"`files.{dest}` must be a path in the app folder or {{content: \"...\"}}.")
        return None
    if folder is None:
        r.add(
            f"`files.{dest}` names a file, and a pasted definition has no folder; "
            "put the text inline as {content: \"...\"}."
        )
        return None
    rel = PurePosixPath(source.strip())
    path = folder / rel
    try:
        if rel.is_absolute() or ".." in rel.parts or not path.resolve().is_relative_to(folder.resolve()):
            r.add(f"`files.{dest}` must be a path inside the app's folder.")
            return None
        if path.stat().st_size > MAX_DEFINITION_BYTES:
            r.add(f"`files.{dest}` is larger than 64 KiB.")
            return None
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        r.add(f"`files.{dest}` names {source}, which is not in the app's folder.")
    except (OSError, UnicodeDecodeError) as exc:
        r.add(f"`files.{dest}` could not be read: {exc}.")
    return None


def _files(r: _Reader, folder: Path | None, data: str | None) -> dict[str, str]:
    raw = r.raw.get("files", {}) or {}
    if not isinstance(raw, dict):
        r.add("`files` must be a mapping of path to template.")
        return {}
    if raw and data is None:
        r.add("`files` are written into `data`, so `data` is required with them.")
    files: dict[str, str] = {}
    for dest, src in raw.items():
        clean = clean_path(dest, absolute=False) if isinstance(dest, str) else None
        if clean is None:
            r.add(f"`files` has {dest!r}, which is not a plain relative path.")
            continue
        text = _template(r, folder, src, clean)
        if text is not None:
            files[clean] = text
            r.placeholders(text, f"`files.{clean}`")
    for path in files:
        if any(other.startswith(path + "/") for other in files):
            r.add(f"`files.{path}` is a file and also the folder of another file; one path cannot be both.")
    return files


def _category(r: _Reader) -> str:
    value = r.raw.get("category", "other")
    if value not in CATEGORIES:
        r.add(f"`category` must be one of {', '.join(CATEGORIES)}.")
        return "other"
    return value


def _tags(r: _Reader) -> tuple[str, ...]:
    raw = r.raw.get("tags", [])
    if not isinstance(raw, list) or not all(isinstance(t, str) for t in raw):
        r.add("`tags` must be a list of short lowercase words.")
        return ()
    if len(raw) > MAX_TAGS:
        r.add(f"`tags` has {len(raw)}; at most {MAX_TAGS} are shown.")
    bad = [t for t in raw if not TAG_RE.match(t)]
    if bad:
        r.add(f"`tags` {', '.join(map(repr, bad))} must be lowercase letters, digits and \"-\", up to 24.")
    return tuple(dict.fromkeys(t for t in raw if TAG_RE.match(t)))[:MAX_TAGS]


def _links(r: _Reader) -> dict[str, str]:
    raw = r.mapping("links", set(LINK_KEYS))
    out: dict[str, str] = {}
    for key in LINK_KEYS:
        value = raw.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or not re.match(r"^https://[^\s\"'<>]{1,290}$", value):
            r.add(f"`links.{key}` must be an https:// address.")
            continue
        out[key] = value
    return out


def _version(r: _Reader) -> tuple[str | None, str | None]:
    raw = r.mapping("version", {"tested", "date"})
    tested, date = raw.get("tested"), raw.get("date")
    if tested is not None and (not isinstance(tested, str) or not VERSION_RE.match(tested)):
        r.add("`version.tested` must be a version such as v0.23.5.")
        tested = None
    if date is not None:
        date = str(date)  # YAML reads 2026-11-28 as a date
        if not DATE_RE.match(date):
            r.add("`version.date` must be a date such as 2026-11-28.")
            date = None
    return tested, date


def _screenshot_captions(r: _Reader) -> dict[str, str]:
    raw = r.raw.get("screenshots", [])
    if not isinstance(raw, list):
        r.add("`screenshots` must be a list of {file, caption}.")
        return {}
    out: dict[str, str] = {}
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or set(item) - {"file", "caption"} or not isinstance(item.get("file"), str):
            r.add(f"`screenshots[{i}]` must be {{file: name.png, caption: ...}}.")
            continue
        name = item["file"]
        if clean_path(name, absolute=False) != name or "/" in name:
            r.add(f"`screenshots[{i}].file` must be a file name inside screenshots/.")
            continue
        caption = item.get("caption", "")
        problem = caption_problem(caption)
        if problem:
            r.add(f"`screenshots[{i}].caption`: {problem}")
            continue
        if name in out:
            r.add(f"`screenshots` lists {name} twice.")
            continue
        out[name] = caption.strip()
    if len(out) > MAX_SCREENSHOTS:
        r.add(f"`screenshots` lists {len(out)}; at most {MAX_SCREENSHOTS} are shown.")
    return out


def parse_spec(raw: Any, *, folder: Path | None = None, source: str = "builtin") -> AppSpec:
    """One definition, or :class:`SpecError` naming every problem at once."""
    if not isinstance(raw, dict):
        raise SpecError(["The definition must be a YAML mapping."])
    r = _Reader(raw)
    # Lone surrogates first, anywhere -- env values and file templates too:
    # one that got stored would fail the whole listing's encoding.
    for where, value in _strings(raw):
        if _SURROGATE.search(value):
            r.add(f"`{where}` has a character that is not valid text.")
    _top_keys(r)
    app_id, title = _identity(r, folder)
    image = _image(r)
    port, ui_path = _ui(r)
    arch = _arch(r)
    command = _command(r)
    data = _data(r)
    ready_path, ready_status = _ready(r)
    needs_tools, min_context = _needs(r)
    rpm, conc, expiry = _key(r)
    user_env, password_env, reset, env = _login_and_env(r)
    files = _files(r, folder, data)
    category = _category(r)
    tags = _tags(r)
    links = _links(r)
    version_tested, version_date = _version(r)
    captions = _screenshot_captions(r)
    for key in ("publisher", "licence", "blurb"):
        value = raw.get(key)
        problem = text_problem(value) if isinstance(value, str) else None
        if problem:
            r.add(f"`{key}` {problem}.")
    if r.problems:
        raise SpecError(r.problems)
    optional = _Reader(raw)  # descriptive fields: never a reason to refuse
    return AppSpec(
        id=app_id,
        title=title,
        image=os.environ.get(image_override_var(app_id), "").strip() or image,
        declared_image=image,
        ui_port=int(port),  # type: ignore[arg-type]
        ui_path=ui_path,
        publisher=optional.text("publisher"),
        licence=optional.text("licence"),
        blurb=optional.text("blurb", limit=300),
        category=category,
        tags=tags,
        links=links,
        version_tested=version_tested,
        version_date=version_date,
        screenshot_captions=captions,
        arch=arch,
        command=command,
        data=data,
        ready_path=ready_path,
        ready_status=ready_status,
        needs_tools=needs_tools,
        min_context=min_context,
        key_rpm=rpm,
        key_max_concurrent=conc,
        key_expiry_days=expiry,
        login_user_env=user_env,
        login_password_env=password_env,
        login_reset=reset,
        env=env,
        files=files,
        source=source,
    )


def parse_text(text: str, *, folder: Path | None = None, source: str = "custom") -> AppSpec:
    if len(text.encode("utf-8")) > MAX_DEFINITION_BYTES:
        raise SpecError(["The definition is larger than 64 KiB."])
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SpecError([f"The definition is not valid YAML: {exc}"]) from None
    return parse_spec(raw, folder=folder, source=source)
