"""Explicit standalone LAN HTTP configuration, never coordinator activation.

The caller owns upstream isolation. No catalog definition or process environment
can enable this listener; standalone_login reads its opt-in literal env file.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import AppError
from .spec import ID_RE

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
HTTP_WARNING = "Unsecured connection — passwords and app traffic are not encrypted. Use only on a trusted private network."


@dataclass(frozen=True)
class GateTarget:
    """An independent software target, not a managed app definition."""

    id: str
    title: str
    ui_port: int
    ui_path: str = "/"


@dataclass(frozen=True)
class GateConfig:
    http_host: str | None
    _problem: str | None = field(default=None, repr=False)
    transport: str = field(default="http", init=False)

    @classmethod
    def from_http(cls, host: str) -> GateConfig:
        name = host.lower()
        tail = name.rsplit(".", 1)[-1]
        if (not host.isascii() or len(host) > 253
                or not all(_LABEL.fullmatch(label) for label in name.split("."))
                or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", tail)):
            return cls(None, "DERATE_LOGIN_HOST must be a DNS hostname without scheme, port, wildcard, path, trailing dot or browser-IPv4 numeric final label.")
        return cls(name)

    @property
    def reason(self) -> str | None:
        return self._problem

    @property
    def warning(self) -> str:
        return HTTP_WARNING

    def require(self, app_id: str | None = None, ui_port: int | None = None) -> None:
        problem = self.reason
        if not problem and app_id is not None and not ID_RE.fullmatch(app_id):
            problem = "The app ID cannot form a valid app login identity."
        if not problem and ui_port is not None and (type(ui_port) is not int or not 1 <= ui_port <= 65535):
            problem = "The app HTTP port must be an integer from 1 to 65535."
        if problem:
            raise AppError("app_gate_unavailable", problem, 409)

    def origin_for(self, app_id: str, ui_port: int | None = None) -> str:
        self.require(app_id, ui_port)
        if ui_port is None:
            raise AppError("app_gate_unavailable", "An app HTTP origin requires its listener port.", 409)
        return f"http://{self.http_host}" + ("" if ui_port == 80 else f":{ui_port}")

    def http_host_matches(self, host_header: str, ui_port: int) -> bool:
        host, separator, port_text = host_header.partition(":")
        if separator and (not re.fullmatch(r"[1-9][0-9]{0,4}", port_text) or int(port_text) > 65535):
            return False
        # One DNS root dot is equivalent, never an authority/suffix escape.
        return (host.lower().removesuffix(".") == self.http_host
                and (int(port_text) if separator else 80) == ui_port)
