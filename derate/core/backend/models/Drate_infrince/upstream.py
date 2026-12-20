"""Find versions: the newest published images of each engine, read from its registry.

Settings -> Engines -> Find versions asks ``GET /api/engines/{engine}/versions``,
which is `search` over the engine's one upstream repository (`UPSTREAM`).
Nothing here pins or launches anything: a result is what the registry says
about a tag, and the screen's "Add as release" writes it to the operator's
catalog as a ``pin_only`` row (`catalog.add_operator_row`), which reaches a
launch only after a pin job has pulled, probed and flag-checked it.

What a registry states, and so what a result may claim:

* Docker Hub (vLLM, SGLang): the push time, the compressed size, and the
  architectures of the manifest's images.
* GHCR (llama.cpp): only the tag names. The architectures of the newest few
  are read from each tag's manifest index; time and size stay ``None`` and
  the screen says "not stated" rather than inventing them.

Neither states the CUDA compute capability an image was built for, so a
result never carries one; the pin job is what proves a machine runs it.

Which tags are offered is a per-engine pattern, so the list is the engine's
own releases (and, on request, its immutable nightlies) rather than every
variant a registry carries: EFA, ROCm, XPU, CANN, Vulkan and single-arch
duplicates of a multi-arch tag are left out. TTS has no entry: its image is
built on each node, not published (CLAUDE.md, "This box").

Standard library only; one module-level cache keyed by (engine, query,
nightlies), `CACHE_TTL_S` long, so a screen that re-renders asks a registry
at most once per window. A registry that cannot be reached is a sentence,
never a raise.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

CACHE_TTL_S = 600.0
TIMEOUT_S = 15.0
#: How many results one search returns, newest first.
LIMIT = 30
#: Docker Hub pages (100 tags each) read per kind, at most.
HUB_PAGES = 5
#: GHCR manifests read per search, for the architectures of the newest tags.
GHCR_MANIFESTS = 8
_USER_AGENT = "derate-engine-search"
_HUB = "https://hub.docker.com/v2/repositories"
_GHCR = "https://ghcr.io"


@dataclass(frozen=True)
class Upstream:
    registry: str  # "dockerhub" | "ghcr"
    repo: str
    #: (pattern, kind, accel): a tag matching ``pattern`` is offered as ``kind``.
    tags: tuple[tuple[re.Pattern[str], str, str], ...]
    #: Docker Hub name filters that reach each kind (it sorts by push time,
    #: and nightlies would otherwise fill every page).
    hub_names: dict[str, str] | None = None

    @property
    def image_prefix(self) -> str:
        return f"ghcr.io/{self.repo}" if self.registry == "ghcr" else self.repo

    def classify(self, tag: str) -> tuple[str, str] | None:
        for pattern, kind, accel in self.tags:
            if pattern.fullmatch(tag):
                return kind, accel
        return None


UPSTREAM: dict[str, Upstream] = {
    "vllm": Upstream(
        "dockerhub", "vllm/vllm-openai",
        (
            (re.compile(r"v\d+\.\d+\.\d+(rc\d+)?(-cu\d+)?"), "release", "cuda"),
            (re.compile(r"(cu\d+-)?nightly-[0-9a-f]{40}"), "nightly", "cuda"),
        ),
        {"release": "v", "nightly": "nightly-"},
    ),
    "sglang": Upstream(
        "dockerhub", "lmsysorg/sglang",
        (
            (re.compile(r"v\d+\.\d+\.\d+(\.post\d+)?(-cu\d+)?"), "release", "cuda"),
            (re.compile(r"nightly-dev-(cu\d+-)?\d{8}-[0-9a-f]{8}"), "nightly", "cuda"),
        ),
        {"release": "v", "nightly": "nightly-dev-"},
    ),
    "llamacpp": Upstream(
        "ghcr", "ggml-org/llama.cpp",
        (
            (re.compile(r"server-cuda(13)?-b\d+"), "release", "cuda"),
            (re.compile(r"server-b\d+"), "release", "cpu"),
        ),
    ),
}


@dataclass(frozen=True)
class Version:
    tag: str
    image: str
    kind: str
    accel: str
    #: ISO 8601 UTC, or None when the registry does not state it.
    pushed_at: str | None
    size_bytes: int | None
    #: e.g. ["amd64", "arm64"]; None when not read.
    arches: list[str] | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag, "image": self.image, "kind": self.kind, "accel": self.accel,
            "pushed_at": self.pushed_at, "size_bytes": self.size_bytes, "arches": self.arches,
        }


Fetch = Callable[[str, dict[str, str]], tuple[Any, dict[str, str]]]


def _fetch(url: str, headers: dict[str, str]) -> tuple[Any, dict[str, str]]:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, **headers})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310 -- fixed https hosts
        return json.load(resp), dict(resp.headers)


_cache: dict[tuple[str, str, bool], tuple[float, dict[str, Any]]] = {}
_lock = threading.Lock()


#: What a registry that is down, cut off or answering nonsense raises.
_UNREADABLE = (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError)


def search(engine: str, query: str = "", *, nightlies: bool = False,
           fetch: Fetch = _fetch, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """``{"engine", "source", "results": [...], "error"}``, newest first.

    ``error`` is a sentence when the registry could not be read (results are
    then empty); ``source`` names the repository, so the screen can say where
    a result came from. ``LookupError`` for an engine with no upstream."""
    up = UPSTREAM.get(engine)
    if up is None:
        raise LookupError(f"{engine} has no published images to search: its image is built on each node.")
    query = query.strip()
    key = (engine, query.lower(), nightlies)
    with _lock:
        hit = _cache.get(key)
        if hit and clock() - hit[0] < CACHE_TTL_S:
            return hit[1]
    source = f"{'GHCR' if up.registry == 'ghcr' else 'Docker Hub'} {up.repo}"
    try:
        found = (_ghcr if up.registry == "ghcr" else _hub)(up, query, nightlies, fetch)
        body = {"engine": engine, "source": source, "results": [v.as_dict() for v in found[:LIMIT]], "error": None}
    except _UNREADABLE as exc:
        reason = getattr(exc, "reason", None) or exc
        return {"engine": engine, "source": source, "results": [],
                "error": f"{source} could not be read: {reason}"}
    with _lock:
        _cache[key] = (clock(), body)
    return body


def clear_cache() -> None:
    with _lock:
        _cache.clear()
        _tag_lists.clear()


def _wanted(up: Upstream, tag: str, query: str, nightlies: bool) -> tuple[str, str] | None:
    kind = up.classify(tag)
    if kind is None or (kind[0] == "nightly" and not nightlies):
        return None
    if query and query.lower() not in tag.lower():
        return None
    return kind


def _hub(up: Upstream, query: str, nightlies: bool, fetch: Fetch) -> list[Version]:
    names = up.hub_names or {}
    kinds = ["release", "nightly"] if nightlies else ["release"]
    seen: dict[str, Version] = {}
    for kind in kinds:
        name = query or names.get(kind, "")
        url: str | None = (f"{_HUB}/{up.repo}/tags?page_size=100&ordering=last_updated"
                           + (f"&name={urllib.parse.quote(name)}" if name else ""))
        found_kind = 0
        rows: list[dict[str, Any]] = []
        # A name filter still matches other variants (SGLang's "v" matches
        # every "dev" nightly), so read on until a page has enough of this
        # kind, at most HUB_PAGES pages.
        for _ in range(HUB_PAGES):
            if url is None or found_kind >= LIMIT // 3:
                break
            body, _ = fetch(url, {})
            page = [t for t in body.get("results") or [] if isinstance(t, dict)]
            rows.extend(page)
            found_kind += sum(1 for t in page if (up.classify(str(t.get("name"))) or ("",))[0] == kind)
            nxt = body.get("next")
            url = nxt if isinstance(nxt, str) and nxt.startswith(_HUB) else None
        for t in rows:
            tag = t.get("name")
            if not isinstance(tag, str) or tag in seen:
                continue
            got = _wanted(up, tag, query, nightlies)
            if got is None:
                continue
            arches = sorted({i["architecture"] for i in t.get("images") or []
                             if isinstance(i, dict) and i.get("architecture") in ("amd64", "arm64")})
            pushed = t.get("tag_last_pushed") or t.get("last_updated")
            size = t.get("full_size")
            seen[tag] = Version(
                tag=tag, image=f"{up.image_prefix}:{tag}", kind=got[0], accel=got[1],
                pushed_at=pushed if isinstance(pushed, str) else None,
                size_bytes=size if isinstance(size, int) and size > 0 else None,
                arches=arches or None,
            )
    return sorted(seen.values(), key=lambda v: v.pushed_at or "", reverse=True)


def _build_number(tag: str) -> int:
    m = re.search(r"-b(\d+)$", tag)
    return int(m.group(1)) if m else -1


def _ghcr(up: Upstream, query: str, nightlies: bool, fetch: Fetch) -> list[Version]:
    token_body, _ = fetch(f"{_GHCR}/token?scope=repository:{up.repo}:pull", {})
    auth = {"Authorization": f"Bearer {token_body['token']}"}
    tags = _ghcr_tags(up, auth, fetch)
    picked = [(t, k) for t in tags if (k := _wanted(up, t, query, nightlies))]
    picked.sort(key=lambda tk: _build_number(tk[0]), reverse=True)
    out: list[Version] = []
    for i, (tag, (kind, accel)) in enumerate(picked[:LIMIT]):
        arches = _ghcr_arches(up, tag, auth, fetch) if i < GHCR_MANIFESTS else None
        out.append(Version(tag=tag, image=f"{up.image_prefix}:{tag}", kind=kind, accel=accel,
                           pushed_at=None, size_bytes=None, arches=arches))
    return out


_tag_lists: dict[str, tuple[float, list[str]]] = {}


def _ghcr_tags(up: Upstream, auth: dict[str, str], fetch: Fetch) -> list[str]:
    """Every tag of the repository, cached apart from the searches: the list
    is paged (llama.cpp has well over 10,000 tags), and a query is filtered
    here rather than read again."""
    now = time.monotonic()
    with _lock:
        hit = _tag_lists.get(up.repo)
        if hit and now - hit[0] < CACHE_TTL_S:
            return hit[1]
    url: str | None = f"{_GHCR}/v2/{up.repo}/tags/list?n=1000"
    tags: list[str] = []
    for _ in range(100):
        if url is None:
            break
        body, headers = fetch(url, auth)
        tags.extend(t for t in body.get("tags") or [] if isinstance(t, str))
        link = headers.get("Link") or headers.get("link")
        # A path on this registry, never a host: the request carries the token.
        m = re.search(r"<([^>]+)>", link or "")
        nxt = urllib.parse.urljoin(_GHCR, m.group(1)) if m else ""
        url = nxt if nxt.startswith(f"{_GHCR}/v2/") else None
    with _lock:
        _tag_lists[up.repo] = (now, tags)
    return tags


_INDEX_TYPES = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))


def _ghcr_arches(up: Upstream, tag: str, auth: dict[str, str], fetch: Fetch) -> list[str] | None:
    """The architectures a tag's manifest index lists; None when it is a
    single manifest (which does not say) or cannot be read."""
    try:
        body, _ = fetch(f"{_GHCR}/v2/{up.repo}/manifests/{tag}", {**auth, "Accept": _INDEX_TYPES})
        found = {str((m.get("platform") or {}).get("architecture")) for m in body.get("manifests") or []
                 if isinstance(m, dict)}
    except _UNREADABLE:
        return None
    arches = sorted(found & {"amd64", "arm64"})
    return arches or None


__all__ = ["CACHE_TTL_S", "UPSTREAM", "Upstream", "Version", "clear_cache", "search"]
