"""Key resolution and redaction.

The rule this module exists to enforce: ``api_key_ref`` is the *name* of an
environment variable or of a key in ``/data/secrets.json`` at mode 0600. It is
never the key itself. Values are resolved at request time and nowhere else.

Two mechanisms, deliberately belt and braces:

1. :class:`SecretStore` resolves a reference to a value and remembers every
   value it has ever handed out.
2. :class:`Redactor` scrubs those values, plus anything that merely *looks*
   like a key, out of any text on its way to a response, a log line, or disk.

The second exists because upstreams echo credentials back in error bodies.
A provider that answers ``401 {"message": "Invalid API key sk-or-v1-abc..."}``
would otherwise put a live key into an error the gateway hands to a client.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import re
from collections.abc import Mapping
from pathlib import Path

from ..config import SECRETS_FILE, data_dir

from backend.core import envspec, fsutil, jsonstore

log = logging.getLogger(__name__)

#: The two shapes of reference the *environment* is consulted for. A reference
#: is a name an admin types, and before this every variable in the
#: coordinator's environment was one -- `DERATE_TOKEN`, `DERATE_HF_TOKEN`,
#: another provider's key -- resolvable and sent as a bearer to whatever
#: `base_url` the same admin chose. Derate mints `DERATE_<ID>_API_KEY`; an
#: operator exports `DERATE_SECRET_<NAME>`. Nothing else in the environment is
#: a provider credential. secrets.json is derate's own file and answers any name.
MINTED_REF_RE = re.compile(r"DERATE_[A-Z0-9_]+_API_KEY")
OPERATOR_REF_RE = re.compile(r"DERATE_SECRET_[A-Z0-9_]+")


def env_resolvable(ref: str) -> bool:
    """Whether *ref* may be read from the environment at all.

    A statically declared variable never is, even when it happens to have the
    minted shape (`DERATE_AUDIT_SINK_TOKEN` is derate's own, not a provider's).
    """
    if ref in envspec.VARIABLES:
        return False
    return bool(MINTED_REF_RE.fullmatch(ref) or OPERATOR_REF_RE.fullmatch(ref))


# -- redaction ---------------------------------------------------------------
#
# Moved to ``derate/core/backend/core/redaction.py`` and re-exported here, unchanged.
# ``logfiles.py`` needs the scrubber on every node, and a worker importing this
# package would pull httpx and the whole provider stack that ``node.py``'s
# docstring promises the worker path never touches. Every existing import site
# -- ``from .secrets import Redactor``, ``from backend.serving.providers import
# looks_like_secret`` -- still resolves through these names.
from backend.core.redaction import (  # noqa: F401
    REDACTED,
    Redactor,
    SecretRedactingFilter,
    SecretsError,
    has_known_key_shape,
    looks_like_secret,
)


class SecretStore:
    """Resolves ``api_key_ref`` to a value. Environment first, then the file.

    Environment wins so an operator can override a stored secret without
    editing the file, and so a container can run with no secrets file at all.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        env: Mapping[str, str] | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else data_dir() / SECRETS_FILE
        self._env = env if env is not None else os.environ
        self.redactor = redactor or Redactor()
        self._cache: dict[str, str] = {}
        self._cache_mtime: float | None = None

    # -- reading -----------------------------------------------------------

    def _load_file(self) -> dict[str, str]:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            self._cache, self._cache_mtime = {}, None
            return self._cache
        if self._cache_mtime is not None and st.st_mtime == self._cache_mtime:
            return self._cache
        if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            log.warning(
                "%s is group or world accessible (mode %o); expected 0600",
                self.path,
                stat.S_IMODE(st.st_mode),
            )
        # Unusable (not JSON, not an object, unreadable): kept as
        # secrets.json.corrupt-<ts> and read as empty, so the next put writes
        # beside it rather than over every key it held. Never fails startup,
        # and never logs content -- every line of this file is a secret.
        raw = jsonstore.load_object(self.path) or {}
        values = {str(k): str(v) for k, v in raw.items()}
        for value in values.values():
            self.redactor.remember(value)
        self._cache, self._cache_mtime = values, st.st_mtime
        return values

    def has(self, ref: str) -> bool:
        return self.get(ref) is not None

    def env_ref(self, ref: str) -> str | None:
        """The *environment's* value for a reference, or None.

        Exposed separately from :meth:`get` because the environment takes
        precedence over the file. A caller about to :meth:`put` needs to know
        whether the name it is writing to is already shadowed -- after the
        write, ``get`` returns the environment's value and the question can no
        longer be asked.
        """
        if not ref or not env_resolvable(ref):
            return None
        value = self._env.get(ref)
        if value is not None:
            self.redactor.remember(value)
        return value

    def get(self, ref: str) -> str | None:
        """Resolve a reference, or None. Never logs, never raises on a miss."""
        if not ref:
            return None
        value = self._env.get(ref) if env_resolvable(ref) else None
        if value is None:
            value = self._load_file().get(ref)
        if value is not None:
            self.redactor.remember(value)
        return value

    # -- writing -----------------------------------------------------------

    def put(self, ref: str, value: str) -> None:
        """Store a secret at mode 0600. Only ever called from an explicit set-key path."""
        current = dict(self._load_file())
        current[ref] = value
        fsutil.write_private_atomic(self.path, json.dumps(current, indent=2, sort_keys=True))
        self.redactor.remember(value)
        self._cache_mtime = None
        log.info("stored secret under reference %s", ref)  # the name, never the value

    def delete(self, ref: str) -> bool:
        current = dict(self._load_file())
        if ref not in current:
            return False
        del current[ref]
        fsutil.write_private_atomic(self.path, json.dumps(current, indent=2, sort_keys=True))
        self._cache_mtime = None
        return True

    def refs(self) -> list[str]:
        """Reference *names* present in the file. Names are safe to show."""
        return sorted(self._load_file())

