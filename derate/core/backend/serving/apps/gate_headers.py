"""Browser-app transport boundary; never infer an upstream from browser headers.

Policy admission lives in gate.py. These helpers validate raw headers before
filtering, preserve repeated fields, and isolate derate credentials from apps.
"""
from __future__ import annotations

import base64
import ipaddress
import re
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

_TOKEN = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_COOKIE_VALUE = re.compile(rb'(?:[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*|"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*")\Z')
_HOP = frozenset({
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"proxy-connection", b"te", b"trailer", b"transfer-encoding", b"upgrade",
})
_REQUEST_PRIVATE = frozenset({b"authorization", b"host", b"origin", b"forwarded", b"via", b"x-real-ip", b"proxy"})


class InvalidHeaders(ValueError):
    """Malformed or ambiguous HTTP metadata; fail closed before forwarding."""


def checked_headers(raw: list[tuple[bytes, bytes]]) -> tuple[list[tuple[bytes, bytes]], set[bytes]]:
    headers = []
    nominated = set()
    lengths = []
    for name, value in raw:
        if not _TOKEN.fullmatch(name) or any(c < 32 and c != 9 or c == 127 for c in value):
            raise InvalidHeaders("invalid header syntax")
        name = name.lower()
        headers.append((name, value))
        if name == b"connection":
            for item in value.split(b","):
                item = item.strip()
                if not _TOKEN.fullmatch(item):
                    raise InvalidHeaders("invalid Connection token")
                nominated.add(item.lower())
        if name == b"content-length":
            lengths.append(value)
    if len(lengths) > 1 or lengths and not re.fullmatch(rb"[0-9]+", lengths[0]):
        raise InvalidHeaders("ambiguous Content-Length")
    return headers, nominated


def reserved_cookie(name: bytes) -> bool:
    name = name.lower()
    for prefix in (b"__host-", b"__secure-"):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    return name.startswith(b"derate")


def _cookie_pair(raw: bytes) -> tuple[bytes, bytes]:
    name, sep, value = raw.strip().partition(b"=")
    if not sep or not _TOKEN.fullmatch(name) or name.startswith(b"$") or not _COOKIE_VALUE.fullmatch(value):
        raise InvalidHeaders("invalid cookie syntax")
    return name, value


def _browser_cookies(value: bytes) -> bytes:
    pairs = []
    for item in value.split(b";"):
        if not item.strip():
            continue
        name, content = _cookie_pair(item)
        if not reserved_cookie(name):
            pairs.append(name + b"=" + content)
    return b"; ".join(pairs)


def _app_cookie(value: bytes, *, secure: bool = True) -> bytes | None:
    pair, *attributes = value.split(b";")
    name, _ = _cookie_pair(pair)
    if reserved_cookie(name) or not secure and name.lower().startswith((b"__host-", b"__secure-")):
        return None
    result = [pair.strip()]
    seen = set()
    for attribute in attributes:
        key, sep, content = attribute.strip().partition(b"=")
        if not _TOKEN.fullmatch(key):
            raise InvalidHeaders("invalid cookie attribute")
        key = key.lower()
        if key in seen:
            raise InvalidHeaders("duplicate cookie attribute")
        seen.add(key)
        # Modern browsers reject SameSite=None without Secure. Explicit LAN HTTP
        # cannot carry Secure, so retain the app session with the stricter Lax scope.
        if not secure and key == b"samesite" and content.strip().lower() == b"none":
            content = b"Lax"
        if key not in {b"domain", b"secure"}:
            result.append(key + (b"=" + content if sep else b""))
    if secure:
        result.append(b"Secure")
    return b"; ".join(result)


def private_endpoint(endpoint: str) -> httpx.URL:
    """Accept only an inspected loopback HTTP origin, never a caller's URL."""
    try:
        parsed = urlsplit(endpoint)
        address = ipaddress.ip_address(parsed.hostname or "")
        valid = (parsed.scheme == "http" and address.is_loopback and parsed.port
                 and parsed.username is None and parsed.password is None
                 and parsed.path in ("", "/") and not parsed.query and not parsed.fragment)
    except ValueError as exc:
        raise InvalidHeaders("invalid private endpoint") from exc
    if not valid:
        raise InvalidHeaders("invalid private endpoint")
    return httpx.URL(endpoint)


def target_url(scope: dict, endpoint: str) -> httpx.URL:
    base = private_endpoint(endpoint)
    path = scope.get("raw_path") or quote(scope["path"], safe="/%:@!$&'()*+,;=-._~").encode("ascii")
    query = scope.get("query_string", b"")
    if not path.startswith(b"/") or any(c < 32 or c == 127 for c in path + query):
        raise InvalidHeaders("invalid request target")
    return base.copy_with(raw_path=path + (b"?" + query if query else b""))


def request_headers(raw: list[tuple[bytes, bytes]], endpoint: str, *,
                    basic: tuple[str, str] | None = None, websocket: bool = False) -> list[tuple[bytes, bytes]]:
    headers, nominated = checked_headers(raw)
    base = private_endpoint(endpoint)
    authority = base.netloc
    result = []
    cookies = []
    for name, value in headers:
        if (name in _HOP or name in nominated or name in _REQUEST_PRIVATE
                or name.startswith((b"x-forwarded", b"x-proxy-", b"x-derate-", b"proxy-"))
                or websocket and name.startswith(b"sec-websocket-")):
            continue
        if name == b"cookie":
            if filtered := _browser_cookies(value):
                cookies.append(filtered)
        else:
            result.append((name, value))
    if cookies:
        result.append((b"cookie", b"; ".join(cookies)))
    result.extend([(b"host", authority), (b"origin", b"http://" + authority)])
    if basic is not None:
        username, password = basic
        if ":" in username or any(c in username + password for c in "\r\n\x00"):
            raise InvalidHeaders("invalid private Basic credentials")
        encoded = base64.b64encode(f"{username}:{password}".encode("utf-8"))
        result.append((b"authorization", b"Basic " + encoded))
    return result


def _location(value: bytes, endpoint: str, origin: str) -> bytes:
    try:
        parsed = urlsplit(value.decode("latin-1"))
        upstream = urlsplit(endpoint)
        # Relative paths already resolve against the public app, not the private
        # endpoint. Absolute and network-path redirects need their origin changed.
        if parsed.netloc and parsed.hostname == upstream.hostname and (parsed.port or 80) == upstream.port:
            if parsed.scheme not in ("", "http") or parsed.username is not None or parsed.password is not None:
                raise InvalidHeaders("invalid upstream redirect")
            public = urlsplit(origin)
            if (public.scheme not in ("http", "https") or not public.netloc or public.username is not None
                    or public.password is not None or public.path or public.query or public.fragment):
                raise InvalidHeaders("invalid public origin")
            return urlunsplit((public.scheme, public.netloc, parsed.path, parsed.query, parsed.fragment)).encode("latin-1")
    except (ValueError, UnicodeError) as exc:
        raise InvalidHeaders("invalid upstream redirect") from exc
    return value


def response_headers(raw: list[tuple[bytes, bytes]], endpoint: str, origin: str, *,
                     websocket: bool = False) -> list[tuple[bytes, bytes]]:
    headers, nominated = checked_headers(raw)
    result = []
    # The downstream listener constructs its own handshake, including Date and
    # Server. Replaying the upstream's Date beside Uvicorn's default creates a
    # duplicate that websockets' handshake setdefault rejects with HTTP 500.
    for name, value in headers:
        if (name in _HOP or name in nominated or name in {b"www-authenticate", b"cache-control", b"expires"}
                or websocket and (name.startswith(b"sec-websocket-")
                                  or name in {b"date", b"server", b"content-length"})):
            continue
        if name == b"set-cookie":
            cookie = _app_cookie(value, secure=origin.startswith("https://"))
            if cookie is not None:
                result.append((name, cookie))
        elif name == b"location":
            result.append((name, _location(value, endpoint, origin)))
        else:
            result.append((name, value))
    if not websocket:
        result.append((b"cache-control", b"private, no-store"))
    return result
