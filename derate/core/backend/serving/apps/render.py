"""Filling an app's placeholders, and packing its files for `docker cp`.

The values are checked against one narrow charset before they go anywhere,
because they land inside YAML, an env file and a container's environment: a
model name with a quote or a newline in it would otherwise be a way to write
arbitrary config. Every value derate substitutes -- a served model name, a
loopback URL, a `derate-` key, an integer -- already fits it.
"""

from __future__ import annotations

import io
import re
import tarfile
import time
from dataclasses import dataclass
from pathlib import PurePosixPath

from .spec import PLACEHOLDER_RE, AppSpec

SAFE_VALUE_RE = re.compile(r"^[A-Za-z0-9._:/@+=-]{1,512}$")


class RenderError(ValueError):
    pass


@dataclass(frozen=True)
class Values:
    base_url: str
    api_key: str
    model: str
    context: int

    def as_dict(self) -> dict[str, str]:
        return {
            "base_url": self.base_url,
            "api_key": self.api_key,
            "model": self.model,
            "context": str(self.context),
        }


def _check(values: Values) -> dict[str, str]:
    out = values.as_dict()
    for name, value in out.items():
        if not SAFE_VALUE_RE.match(value):
            raise RenderError(
                f"{name} {value!r} has a character that cannot be written into an app's "
                "configuration safely."
            )
    return out


def fill(text: str, values: Values) -> str:
    table = _check(values)
    return PLACEHOLDER_RE.sub(lambda m: table[m.group(1)], text)


@dataclass(frozen=True)
class Rendered:
    env: dict[str, str]
    command: tuple[str, ...]
    files: dict[str, str]


def render(spec: AppSpec, values: Values, *, login: tuple[str, str] | None = None) -> Rendered:
    env = {name: fill(value, values) for name, value in spec.env.items()}
    if login is not None and spec.has_login:
        env[spec.login_user_env] = login[0]  # type: ignore[index]
        env[spec.login_password_env] = login[1]  # type: ignore[index]
    return Rendered(
        env=env,
        command=tuple(fill(arg, values) for arg in spec.command),
        files={dest: fill(text, values) for dest, text in spec.files.items()},
    )


def build_tar(data: str, files: dict[str, str], *, clock=time.time) -> bytes:
    """A tar of *files* placed under *data*, to extract at the container's "/".

    Extracted at "/" with full paths rather than at *data* itself, so `docker
    cp` creates any missing parent and the tar carries no directory entry that
    would reset the volume root's owner or mode. 0644: the image fixes owners
    at start (Hermes chowns `.env` and `config.yaml`), and the volume is
    reachable only from inside the container and by root on the host.
    """
    buf = io.BytesIO()
    root = PurePosixPath(data.lstrip("/"))
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for dest in sorted(files):
            body = files[dest].encode("utf-8")
            info = tarfile.TarInfo(str(root / dest))
            info.size = len(body)
            info.mode = 0o644
            info.mtime = int(clock())
            tar.addfile(info, io.BytesIO(body))
    return buf.getvalue()
