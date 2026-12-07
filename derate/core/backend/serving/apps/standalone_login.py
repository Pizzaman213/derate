"""Opt-in login for independently operated, loopback-only HTTP software.

Run with ``python -m backend.serving.apps.standalone_login --env-file .env``.
This owns only the gate listener, never the upstream process or Docker policy.
Exit status 0 means disabled or gracefully stopped; 1 means refused/failed;
argparse uses status 2 for invalid command-line usage.
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import stat
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

import backend
from backend.serving.gateway.settings import GatewaySettings

from .gate_access import AppGateAccess
from .gate_config import GateConfig, GateTarget, HTTP_WARNING
from .gate_runtime import GateRuntime

PREFIX = "DERATE_" + "LOGIN_"
FIELDS = ("ENABLED", "APP_ID", "TITLE", "HOST", "PORT", "UPSTREAM", "USERNAME", "PASSWORD", "STATE_DIR")
ENV_LIMIT = 65536

class LoginRefusal(ValueError):
    """Controlled operator-facing diagnostic; never include setting values."""


def read_env_file(path: Path) -> dict[str, str]:
    """Bounded literal KEY=VALUE; optional matching quotes, no interpolation."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(ENV_LIMIT + 1)
    except OSError:
        raise LoginRefusal("Cannot read --env-file; ensure the file exists and is readable.") from None
    if len(raw) > ENV_LIMIT:
        raise LoginRefusal("The env file exceeds 64 KiB.")
    values: dict[str, str] = {}
    for number, line in enumerate(raw.decode("utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise LoginRefusal(f"Invalid KEY=VALUE syntax at env line {number}.")
        value = value.strip()
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0] or value[0] in value[1:-1]:
                raise LoginRefusal(f"Invalid quoted value at env line {number}.")
            value = value[1:-1]
        elif any(c.isspace() for c in value) or "'" in value or '"' in value:
            raise LoginRefusal(f"Quote the complete value at env line {number}.")
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise LoginRefusal(f"Control character at env line {number}.")
        if key in values:
            raise LoginRefusal(f"Duplicate key at env line {number}.")
        if key.startswith(PREFIX) and key[len(PREFIX):] not in FIELDS:
            raise LoginRefusal(f"Unknown login setting at env line {number}.")
        values[key] = value
    return values


@dataclass(frozen=True)
class StandaloneConfig:
    gate: GateConfig
    spec: GateTarget
    upstream: str
    username: str
    password: str = field(repr=False)
    state_dir: Path

    @classmethod
    def from_file(cls, path: Path) -> StandaloneConfig | None:
        values = read_env_file(path)
        enabled = values.get(PREFIX + "ENABLED", "false")
        if enabled not in {"true", "false"}:
            raise LoginRefusal("DERATE_LOGIN_ENABLED must be exactly true or false.")
        if enabled != "true":
            return None
        for name in FIELDS[1:]:
            if not values.get(PREFIX + name):
                raise LoginRefusal(f"{PREFIX}{name} is required when login is enabled.")
        get = lambda name: values[PREFIX + name]
        port_text = get("PORT")
        if not re.fullmatch(r"[1-9][0-9]{0,4}", port_text) or int(port_text) > 65535:
            raise LoginRefusal("DERATE_LOGIN_PORT must be a canonical port from 1 to 65535.")
        port = int(port_text)
        # Literal IPv4 only: no DNS resolution, credentials, paths or URL aliases.
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", get("UPSTREAM"))
        if not match or int(match[1]) > 65535 or int(match[1]) == port:
            raise LoginRefusal("DERATE_LOGIN_UPSTREAM must be http://127.0.0.1:<port>, separate from the login port.")
        title = get("TITLE")
        if len(title) > 200:
            raise LoginRefusal("DERATE_LOGIN_TITLE must be at most 200 characters.")
        state_dir = Path(get("STATE_DIR"))
        if not state_dir.is_absolute():
            raise LoginRefusal("DERATE_LOGIN_STATE_DIR must be an absolute private directory.")
        gate = GateConfig.from_http(get("HOST"))
        spec = GateTarget(get("APP_ID"), title, port)
        gate.require(spec.id, spec.ui_port)
        return cls(gate, spec, get("UPSTREAM"), get("USERNAME"), get("PASSWORD"), state_dir)


def gate_build_dir() -> Path:
    """Resolve beside the backend package in derate/core, not the app catalog."""
    source_root = Path(backend.__file__).resolve().parent.parent
    return source_root / "frontend" / "dist" / "app-gate"


class StandaloneLogin:
    def __init__(self, config: StandaloneConfig) -> None:
        self.config = config
        self.access = AppGateAccess(config.gate, config.state_dir / "app-auth.sqlite")
        self.runtime = GateRuntime(config.gate, self.access, gate_build_dir(), GatewaySettings(),
                                   listener_spec=config.spec)

    def start(self) -> None:
        config = self.config
        config.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = config.state_dir.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077
                or info.st_uid != os.getuid()):
            raise LoginRefusal("DERATE_LOGIN_STATE_DIR must be an owned, non-symlink directory with mode 0700.")
        try:
            # Every boot revokes previous sessions, including unchanged credentials.
            self.access.auth.set_password(config.spec.id, config.username, config.password)
            if not self.runtime.start():
                raise LoginRefusal(self.runtime.error or "The login runtime could not start.")
            self.runtime.register(config.spec, config.upstream)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self.runtime.close()
        self.access.close()

    def healthy(self) -> bool:
        try:
            self.runtime.require(self.config.spec)
            return True
        except Exception:
            return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", required=True, type=Path)
    args = parser.parse_args(argv)
    service = None
    previous = {}
    stopped = threading.Event()
    try:
        config = StandaloneConfig.from_file(args.env_file)
        if config is None:
            print("App login disabled; no listener started.")
            return 0
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, lambda *_: stopped.set())
        print(HTTP_WARNING, file=sys.stderr)
        print("Bind the actual software ONLY to 127.0.0.1 and remove public port publications; this wrapper cannot close existing bypasses.", file=sys.stderr)
        service = StandaloneLogin(config)
        service.start()
        print(f"App login: {config.gate.origin_for(config.spec.id, config.spec.ui_port)}/_derate/account", flush=True)
        while not stopped.wait(0.5):
            if not service.healthy():
                raise LoginRefusal("The app login listener stopped; restart the wrapper.")
        return 0
    except LoginRefusal as exc:
        print(f"App login refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        # Parser/auth/transport exceptions may contain input: never print their text.
        print(f"App login refused ({type(exc).__name__}); check the documented configuration and private state/build permissions.", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
        for signum, handler in previous.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(main())
