"""Identity-neutral username validation and opaque-session primitives.

Admin and app stores share these rules, never identities or session lookups.
"""
from __future__ import annotations

import hashlib
import re

# Session activity is persisted no more often than this.
TOUCH_INTERVAL_S = 60.0
USERNAME_MAX_LEN = 64
# Printable ASCII punctuation is allowed, but spaces and path separators are not.
_USERNAME_RE = re.compile(r"^[!-.0-~]+$")


def hash_cookie(cookie_value: str) -> str:
    return hashlib.sha256(cookie_value.encode("utf-8")).hexdigest()


def valid_username(username: str) -> str:
    name = (username or "").strip()
    if not name:
        raise ValueError("username must not be empty")
    if len(name) > USERNAME_MAX_LEN:
        raise ValueError(f"username must be at most {USERNAME_MAX_LEN} characters")
    if not _USERNAME_RE.match(name):
        raise ValueError(
            "username may contain letters, digits and punctuation, but no spaces or /"
        )
    return name
