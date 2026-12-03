"""Key material, recognised and scrubbed. No dependencies but the standard library.

This started inside ``providers/secrets.py`` and stayed there while the only
thing that could touch a credential was a provider. It is here because that
stopped being true: ``derate/core/backend/core/logfiles.py`` writes log files on every
node, worker and coordinator alike, and cannot write a line it has not scrubbed
-- while ``derate/core/backend/node.py``'s own contract is that the worker path
imports nothing from ``backend.serving.providers``, which pulls httpx and eleven
modules a worker has no use for. Two rules that cannot both hold with the
scrubber in the providers package, and one small module that lets both hold.

``providers/secrets.py`` re-exports every name below, so
``from .secrets import Redactor`` and ``from backend.serving.providers import
looks_like_secret`` keep working and nothing else moved.

The rule the whole thing exists to enforce: ``api_key_ref`` is the *name* of an
environment variable or of a key in ``secrets.json`` at mode 0600, never the
key itself. :class:`Redactor` is the backstop for when something goes wrong
anyway -- upstreams echo credentials back in error bodies, and a provider that
answers ``401 {"message": "Invalid API key sk-or-v1-abc..."}`` would otherwise
put a live key into an error the gateway hands to a client, or into a log file
somebody pastes into an issue.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import quote

#: What a scrubbed value is replaced with. The canonical spelling -- see
#: ``derate/core/backend/contracts/derived.py``, which fails a test if a copy of it
#: anywhere else stops matching.
REDACTED = "***"

#: derate's own API keys, ``derate-<key_id>_<secret>``, anywhere in a string. A
#: copy of ``backend.access.keys.format.KEY_PATTERN`` -- this module may import
#: nothing from the keys package (see the module docstring) -- held equal to it
#: by a row in ``derate/core/backend/contracts/derived.py``.
KEY_PATTERN = r"\bderate-[a-z0-9]{10}_[A-Za-z0-9_\-]{32,}"


#: Field / variable names whose VALUE is always a secret, whatever it looks
#: like: a runtime's per-deployment API key (hex, so no vendor prefix gives it
#: away) and the audit sink's bearer. Scrubbed by name below wherever they
#: appear as `NAME=value` or `"name": "value"`.
SECRET_FIELDS = frozenset({
    "runtime_api_key",
    "VLLM_API_KEY",
    "SGLANG_API_KEY",
    # The removed tts runtime's key (issue #61). Kept: recipe files and
    # logs written while it existed can still carry `DERATE_TTS_API_KEY=...`.
    "DERATE_TTS_API_KEY",
    "DERATE_AUDIT_SINK_TOKEN",
})

#: An enrollment token, ``ej_<8 hex id>_<secret>``: a credential that admits a
#: machine to the cluster, and the thing pasted into an install command. The
#: shape ``cluster/registry/enrollment.py::_new_token`` mints (``TOKEN_PREFIX``,
#: ``token_hex(4)``, ``token_urlsafe(24)``); this module may import nothing from
#: the cluster package (see the module docstring), so the shape is restated.
ENROLLMENT_TOKEN_PATTERN = r"\bej_[0-9a-f]{8}_[A-Za-z0-9_\-]{20,}"

# Token shapes common enough to be worth catching even when we never resolved
# them ourselves. Conservative: a known vendor prefix plus a long opaque tail.
_KEY_PATTERNS = [
    re.compile(KEY_PATTERN),
    re.compile(ENROLLMENT_TOKEN_PATTERN),
    re.compile(r"\bsk-or-v1-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bsk-proj-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bgsk_[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{20,}"),
    re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{16,}"),
    re.compile(r"(?i)\b(api[-_]?key|access[-_]?token)\s*[=:]\s*[\"']?[A-Za-z0-9._\-]{20,}"),
    # SECRET_FIELDS by name -- the shape sparkrun's echoed `docker run -e
    # VLLM_API_KEY=...` and a stray dict repr take. The pattern above misses
    # them: `_` is a word character, so `\bapi` never matches inside
    # `VLLM_API_KEY`.
    re.compile(
        r"\b(?:%s)[\"']?\s*[=:]\s*[\"']?[^\s\"',}]{8,}" % "|".join(sorted(SECRET_FIELDS))
    ),
]


# Minimum length before we bother scrubbing a literal. Below this a "secret"
# is more likely to be a substring of ordinary prose than a credential.
_MIN_SCRUB_LEN = 8


class SecretsError(Exception):
    """Something is wrong with the secret store itself, not with a lookup."""


def looks_like_secret(value: str) -> bool:
    """True when a string looks like key material rather than a reference.

    Used to reject a provider spec where somebody pasted the key into
    ``api_key_ref`` or into ``base_url``. That mistake would otherwise put a
    live key into every listing, since a reference is safe to display.
    """
    if not value:
        return False
    if any(p.search(value) for p in _KEY_PATTERNS):
        return True
    # An env var name is short, uppercase-ish, and has no long random run.
    # Anything with 32+ contiguous mixed-case-and-digit characters is a key.
    return bool(re.search(r"[A-Za-z0-9_\-]{32,}", value) and re.search(r"\d", value)
                and re.search(r"[a-z]", value) and re.search(r"[A-Z0-9]", value))


def has_known_key_shape(value: str) -> bool:
    """True only for a *recognised* credential shape -- no length heuristic.

    The screen :func:`looks_like_secret` applies is right for a field that is
    stored and echoed, where a false positive costs a rename and a false
    negative leaks a key. It is wrong for a field that is neither, because its
    fallback -- 32+ contiguous mixed-case-and-digit characters -- is also the
    shape of an ordinary model name. Every GGUF variant of
    ``mistralai/Mistral-Small-24B-Instruct-2501`` is refused by it, while
    ``Qwen2.5`` and ``Llama-3.1`` pass because their dots break the run: a
    whole model family failing in a way that reads as random.

    So this keeps the vendor-prefixed patterns, which have no false positives
    worth the name, and drops the entropy guess. Use it where the value is
    passed through to an upstream and never persisted or displayed.
    """
    if not value:
        return False
    return any(p.search(value) for p in _KEY_PATTERNS)


class Redactor:
    """Scrubs known and probable key material out of text.

    One instance is shared by the store, the service, and the log filter, so a
    value resolved once is scrubbed everywhere afterwards.
    """

    def __init__(self) -> None:
        self._values: set[str] = set()

    def remember(self, value: str | None) -> None:
        """Remember ``value`` and the spellings it takes in a URL or a JSON
        string, so a key echoed back percent-encoded or escaped is caught too."""
        if value and len(value) >= _MIN_SCRUB_LEN:
            self._values.add(value)
            for variant in (quote(value, safe=""), json.dumps(value)[1:-1]):
                if variant != value:
                    self._values.add(variant)

    def scrub(self, text: str) -> str:
        if not text:
            return text
        # Longest first, so an overlapping prefix cannot leave a tail behind.
        for value in sorted(self._values, key=len, reverse=True):
            if value in text:
                text = text.replace(value, REDACTED)
        for pattern in _KEY_PATTERNS:
            text = pattern.sub(REDACTED, text)
        return text

    def scrub_bytes(self, raw: bytes) -> bytes:
        return self.scrub(raw.decode("utf-8", "replace")).encode("utf-8")

    def contains_secret(self, text: str) -> bool:
        """True if any *remembered* value appears verbatim in the text.

        Deliberately narrower than :meth:`scrub`: this answers "did we leak a
        key we hold", which is the question the assertion below wants.
        """
        return any(v in text for v in self._values)

    def assert_clean(self, text: str, where: str) -> None:
        """Raise rather than emit key material. Used on every serialization path."""
        if self.contains_secret(text):
            raise SecretsError(f"refusing to emit key material in {where}")


#: Formats a traceback exactly as a handler's own formatter would, so the text
#: scrubbed here is the text that would have been written.
_TRACEBACK_FORMATTER = logging.Formatter()


class SecretRedactingFilter(logging.Filter):
    """Attach to any logger that could touch provider material.

    We do not log request bodies at all, but a stray exception message is
    exactly the sort of thing that carries a key into a log file -- and the
    exception rides in ``exc_info``, not in the message. ``log.exception`` on
    an ``httpx`` error prints the request URL, a ``KeyError`` prints the
    missing key, a frame's repr prints a header dict. So the traceback is
    formatted HERE, scrubbed, and handed on as ``exc_text``:
    ``logging.Formatter.format`` prints a set ``exc_text`` as-is and formats
    ``exc_info`` only when there is none, so no formatter after this one
    re-renders the unscrubbed original. ``stack_info`` is scrubbed in place.

    ``exc_info`` itself is left on the record. Clearing it would strip the
    traceback from ``cluster/telemetry/loghandler.py``, which renders
    ``exc_info`` itself and scrubs the result with its own redactor -- and a
    filter only runs for its own handler, so the journal would lose every
    traceback whenever stderr's filter happened to run first.
    """

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - a broken record is not our problem
            message = None
        if message is not None:
            scrubbed = self._redactor.scrub(message)
            if scrubbed != message:
                record.msg = scrubbed
                record.args = ()
        if record.exc_info and not record.exc_text:
            try:
                record.exc_text = _TRACEBACK_FORMATTER.formatException(record.exc_info)
            except Exception:  # pragma: no cover - an unformattable traceback
                record.exc_text = "(traceback withheld: it could not be formatted)"
        if record.exc_text:
            record.exc_text = self._redactor.scrub(record.exc_text)
        if record.stack_info:
            record.stack_info = self._redactor.scrub(record.stack_info)
        return True


def printable(s: str, limit: int = 512) -> str:
    """*s* safe to put on one line a human reads: every character that is not
    printable becomes ``\\xNN`` (``\\uNNNN`` above 0xFF), and the result is cut
    at *limit* characters with a trailing ``…``.

    For log lines and text reports only -- a stored row keeps the raw value.
    A path decoded from ``%0A``, a typed username or an ESC sequence would
    otherwise start a forged line in ``node.log`` or reach the investigator's
    terminal as a control sequence.
    """
    out: list[str] = []
    for c in str(s):
        if c.isprintable():
            out.append(c)
        elif ord(c) <= 0xFF:
            out.append(f"\\x{ord(c):02x}")
        else:
            out.append(f"\\u{ord(c):04x}")
    text = "".join(out)
    if len(text) > limit:
        text = text[:limit] + "…"
    return text
