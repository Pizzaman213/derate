"""Fetching a definition from a URL, without becoming a way into the LAN.

`POST /api/apps/import` makes the coordinator fetch a URL an admin typed, and
a coordinator that fetches whatever it is told is a proxy into every address
it can reach. So the fetch is narrow on purpose:

* ``https`` only, port 443 only, no credentials in the URL;
* the host is resolved once, every address is checked, and the connection is
  made to that checked address -- with the name kept for SNI and the
  certificate -- so a second DNS answer cannot swap in a private one;
* loopback, private, link-local, multicast, reserved and unspecified
  addresses are refused, including IPv4 mapped into IPv6;
* no redirect is followed, and the body stops at 64 KiB.

A ``github.com/<owner>/<repo>/blob/<ref>/<path>`` link is rewritten to its
``raw.githubusercontent.com`` form, because that is what people copy.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import time
from typing import Callable
from urllib.parse import urlsplit

from .spec import MAX_DEFINITION_BYTES as MAX_BYTES

TIMEOUT_S = 10.0

_GITHUB_BLOB = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/blob/(.+)$")


class ImportRefused(ValueError):
    pass


def normalise(url: str) -> str:
    url = url.strip()
    m = _GITHUB_BLOB.match(url)
    if m:
        return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{m.group(3)}"
    return url


def _address_refusal(ip: ipaddress._BaseAddress) -> str | None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return f"{ip} is not a public address"
    return None


Resolver = Callable[[str, int], list[str]]


def registry_refusal(image: str, *, resolve: "Resolver | None" = None, private_ok: bool = False) -> str | None:
    """Why the coordinator must not ask *image*'s registry anything, or None.

    An imported definition names its own registry, so checking that the
    image exists would otherwise be a request to any host:port the definition
    chooses -- the same reach this module refuses for the definition itself.
    An image with no registry part is Docker Hub's and needs no check.

    *private_ok* is for the pull an admin asks for by pressing Install: a
    registry on this machine or the LAN is a legitimate place to keep images,
    so only link-local (cloud metadata), multicast, reserved and unspecified
    addresses are refused there.
    """
    first, sep, _ = image.partition("/")
    if not sep or not ("." in first or ":" in first or first == "localhost"):
        return None
    if first.startswith("["):
        host = first[1:first.find("]")] if "]" in first else first
    else:
        host = first.rsplit(":", 1)[0] if first.count(":") == 1 else first
    try:
        ip = ipaddress.ip_address(host)
        addresses = [str(ip)]
    except ValueError:
        try:
            addresses = (resolve or _resolve)(host, 443)
        except OSError:
            return f"{host} could not be resolved."
    for addr in addresses:
        ip = ipaddress.ip_address(addr)
        if private_ok:
            if ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                return f"the registry {host} is at {ip}, which is never a registry."
            continue
        reason = _address_refusal(ip)
        if reason:
            return f"the registry {host} is {reason}; derate only checks images on public registries."
    return None


def _resolve(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Connects to an address already checked, keeping *host* for TLS."""

    def __init__(self, host: str, address: str, **kw) -> None:
        super().__init__(host, 443, **kw)
        self._address = address

    def connect(self) -> None:  # pragma: no cover - exercised against the network
        sock = socket.create_connection((self._address, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


Opener = Callable[[str, str, str], tuple[int, dict[str, str], bytes]]


def _open(host: str, address: str, path: str) -> tuple[int, dict[str, str], bytes]:
    conn = _PinnedHTTPS(host, address, timeout=TIMEOUT_S, context=ssl.create_default_context())
    try:
        conn.request("GET", path, headers={"User-Agent": "derate-apps", "Accept": "text/plain, */*"})
        resp = conn.getresponse()
        # The socket timeout bounds each read, not the whole body; a server
        # dripping a byte at a time is cut off here.
        deadline = time.monotonic() + TIMEOUT_S
        chunks: list[bytes] = []
        size = 0
        while size <= MAX_BYTES:
            if time.monotonic() > deadline:
                raise OSError("the body did not arrive in time")
            chunk = resp.read1(8192)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, b"".join(chunks)
    finally:
        conn.close()


def fetch(url: str, *, resolve: Resolver = _resolve, open_: Opener = _open) -> tuple[str, str]:
    """``(normalised url, text)`` or :class:`ImportRefused` saying why."""
    url = normalise(url)
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ImportRefused("That is not a URL.") from None
    if parts.scheme != "https":
        raise ImportRefused("Only https:// links can be imported.")
    if parts.username or parts.password:
        raise ImportRefused("A link with a username or password in it cannot be imported.")
    try:
        port = parts.port
    except ValueError:
        raise ImportRefused("That URL's port is not a number.") from None
    if port not in (None, 443):
        raise ImportRefused("Only links on the standard https port can be imported.")
    host = parts.hostname or ""
    if not host:
        raise ImportRefused("That URL has no host.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        raise ImportRefused("Import from a host name, not an address.")
    try:
        addresses = resolve(host, 443)
    except OSError as exc:
        raise ImportRefused(f"{host} could not be resolved: {exc}") from None
    if not addresses:
        raise ImportRefused(f"{host} could not be resolved.")
    for addr in addresses:
        reason = _address_refusal(ipaddress.ip_address(addr))
        if reason:
            raise ImportRefused(f"{host} resolves to {reason}; only public hosts can be imported from.")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        status, headers, body = open_(host, addresses[0], path)
    except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
        raise ImportRefused(f"{host} could not be fetched: {exc}") from None
    if 300 <= status < 400:
        raise ImportRefused(
            f"{host} answered with a redirect to {headers.get('location', 'somewhere else')}; "
            "import that link directly."
        )
    if status != 200:
        raise ImportRefused(f"{host} answered HTTP {status}.")
    if len(body) > MAX_BYTES:
        raise ImportRefused("That file is larger than 64 KiB, which no definition is.")
    try:
        return url, body.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportRefused("That file is not text.") from None
