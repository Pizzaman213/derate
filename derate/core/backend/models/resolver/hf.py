"""HuggingFace hub access: metadata only, never weights.

Everything here is a plain HTTP GET against the hub API or a ``resolve`` URL.
We deliberately avoid ``transformers`` and avoid downloading shards: resolution
sits in a UI request path and has a two second cold budget.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field as dataclass_field
from typing import Any
from urllib.parse import quote

import requests

from .types import MetadataUnavailable, ModelNotFound

DEFAULT_ENDPOINT = "https://huggingface.co"

_HUB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+")


def is_hub_id(s: str) -> bool:
    """``owner/name`` as the hub spells it, with no ``..`` segment (R4).

    Checked before any URL is built from an id, so ``quote(..., safe='/')``
    never carries a traversal segment to the hub.
    """
    return bool(_HUB_ID.fullmatch(s)) and ".." not in s.split("/")


def base_model(tags: tuple[str, ...] | list[str]) -> str | None:
    """The repository a GGUF repository was quantized from, off its hub tags.

    The hub writes ``base_model:quantized:<repo>`` for a quantization of a
    model and plain ``base_model:<repo>`` for every base a card names; unsloth,
    bartowski and Qwen's own GGUF repositories all carry the first. The GGUF
    header does not: ``general.repo_url`` names the quantizer's page, not the
    base. Exactly one repository or None -- a card naming two bases (a merge)
    has no single config and tokenizer to hand vLLM, and guessing one would
    load the wrong vocabulary with nothing to say so.
    """
    # A plain `base_model:` is every base the card names, whatever the
    # relation; it is read only when the hub named no relation at all, so an
    # adapter's or a fine-tune's base is never taken for a quantization's.
    related = any(t.startswith("base_model:") and ":" in t[len("base_model:"):] for t in tags)
    for prefix in ("base_model:quantized:",) if related else ("base_model:quantized:", "base_model:"):
        named = {t[len(prefix):] for t in tags if t.startswith(prefix)}
        # The publisher writes these tags and the value reaches vLLM's argv as
        # `--tokenizer` and the node agent's weights route as `repo`, which
        # asks `is_hub_id` too: only a plain owner/name, never a path.
        named = {n for n in named if is_hub_id(n)}
        if named:
            return named.pop() if len(named) == 1 else None
    return None


DEFAULT_TIMEOUT = float(os.environ.get("DERATE_HF_TIMEOUT", "8.0"))
_USER_AGENT = "derate-resolver/1.0"


def hf_token() -> str | None:
    for var in ("DERATE_HF_TOKEN", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        value = os.environ.get(var)
        if value:
            return value.strip()
    return None


def hf_endpoint() -> str:
    return os.environ.get("HF_ENDPOINT", DEFAULT_ENDPOINT).rstrip("/")


@dataclass
class ModelInfo:
    """The subset of the hub's model record we act on."""

    model_id: str
    sha: str | None
    siblings: tuple[str, ...]
    safetensors: dict[str, Any] | None
    gguf: dict[str, Any] | None
    tags: tuple[str, ...]
    #: File name to size in bytes, when the hub reported blob sizes.
    file_sizes: dict[str, int] = dataclass_field(default_factory=dict)
    #: Popularity and provenance, as the hub reported them. None when absent.
    downloads: int | None = None
    likes: int | None = None
    last_modified: str | None = None
    license: str | None = None
    gated: bool | None = None
    pipeline_tag: str | None = None

    def has_file(self, name: str) -> bool:
        return name in self.siblings

    def shard_bytes(self) -> int | None:
        """On-disk bytes of the shards a runtime actually loads.

        Repos carry duplicate copies of the same weights: GPT-OSS ships an
        ``original/`` tree, Mistral ships ``consolidated.safetensors`` beside
        the sharded files. Counting either doubles the weight footprint, so
        see :func:`loaded_shards` for which files count.
        """
        total = sum(self.file_sizes[name] for name in loaded_shards(self.file_sizes))
        return total or None

    def gguf_files(self) -> list[str]:
        return [f for f in self.siblings if f.lower().endswith(".gguf")]

    def safetensors_total(self) -> int | None:
        """Total parameters as the hub counted them from the shard headers."""
        if not self.safetensors:
            return None
        total = self.safetensors.get("total")
        if isinstance(total, int) and total > 0:
            return total
        params = self.safetensors.get("parameters")
        if isinstance(params, dict) and params:
            summed = sum(v for v in params.values() if isinstance(v, int))
            return summed or None
        return None


def loaded_shards(names: Iterable[str]) -> list[str]:
    """The ``.safetensors`` files a runtime loads, sorted, judged by name alone.

    The fallback for when the repo's ``model.safetensors.index.json`` cannot be
    read; the resolver prefers that index, which names every file a runtime
    opens. Root level only: a subdirectory is a second copy (GPT-OSS's
    ``original/``). Beside a ``model*`` set, another root file counts only when
    it is itself a numbered shard series: RadixArk's
    ``layer-00000-experts-0000-0127.safetensors`` is (202 files, 68 GB of
    routed experts the old ``model*``-only rule dropped), while
    ``gemma-2-2b-it.safetensors`` (a whole duplicate) and
    ``adapter_model.safetensors`` are not. ``consolidated*`` is Mistral's
    duplicate and counts only when it is all there is.
    """
    root = sorted(
        name for name in names if name.endswith(".safetensors") and "/" not in name
    )
    canonical = [n for n in root if n.startswith("model")]
    if canonical:
        series = [
            n for n in root
            if not n.startswith(("model", "consolidated")) and _SHARD_SERIES.search(n)
        ]
        return sorted(canonical + series)
    sharded = [n for n in root if not n.startswith("consolidated")]
    return sharded or root


#: A run of four or more digits: the numbering of a shard series
#: (``-00001-of-00004``, ``layer-00012-experts-0128-0255``), which a model's
#: own name (``gemma-2-2b-it``, ``Llama-3.1-8B``) never has.
_SHARD_SERIES = re.compile(r"\d{4,}")


def hub_stats_from(data: dict[str, Any]) -> dict[str, Any]:
    """The popularity/provenance fields of a hub model record, typed.

    ``license`` prefers ``cardData.license`` and falls back to a
    ``license:<id>`` tag. ``gated`` is ``false`` or the gating mode string.
    """
    def _int(v: Any) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    def _str(v: Any) -> str | None:
        return v if isinstance(v, str) and v else None

    card = data.get("cardData")
    license_ = _str(card.get("license")) if isinstance(card, dict) else None
    if license_ is None:
        for tag in data.get("tags") or ():
            if isinstance(tag, str) and tag.startswith("license:") and len(tag) > 8:
                license_ = tag[8:]
                break
    gated_raw = data.get("gated")
    gated = None if gated_raw is None else bool(gated_raw)
    return {
        "downloads": _int(data.get("downloads")),
        "likes": _int(data.get("likes")),
        "last_modified": _str(data.get("lastModified")),
        "license": license_,
        "gated": gated,
        "pipeline_tag": _str(data.get("pipeline_tag")),
    }


HUB_SORTS = ("downloads", "trendingScore", "lastModified", "likes")
_SEARCH_EXPAND = (
    "downloads", "likes", "lastModified", "trendingScore",
    "pipeline_tag", "tags", "gated",
)


class HubClient:
    """Thin, timeout-bounded hub client. One session, kept warm."""

    def __init__(
        self,
        endpoint: str | None = None,
        token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        session: requests.Session | None = None,
    ) -> None:
        self.endpoint = (endpoint or hf_endpoint()).rstrip("/")
        self.token = token if token is not None else hf_token()
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": _USER_AGENT})
        if self.token:
            self.session.headers["Authorization"] = f"Bearer {self.token}"

    # ---- low level -----------------------------------------------------

    def _get(self, url: str, **kwargs: Any) -> requests.Response:
        try:
            return self.session.get(url, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:  # network down, DNS, TLS
            raise MetadataUnavailable(f"hub request failed: {url}: {exc}") from exc

    def _raise_for(self, resp: requests.Response, model_id: str, what: str) -> None:
        if resp.status_code == 404:
            raise ModelNotFound(f"{what} not found for {model_id!r}")
        if resp.status_code in (401, 403):
            # The hub answers 401 for a repo that does not exist as well as for
            # one you may not read, so say both rather than send someone hunting
            # for a token when they have a typo.
            raise MetadataUnavailable(
                f"cannot read {what} for {model_id!r} (HTTP {resp.status_code}): the "
                "repo does not exist, or it is gated or private. Check the id; if it "
                "is right, set HF_TOKEN to a token that has accepted the licence."
            )
        if resp.status_code == 429:
            raise MetadataUnavailable(f"hub rate limited while fetching {what} for {model_id!r}")
        if resp.status_code >= 400:
            raise MetadataUnavailable(
                f"hub returned HTTP {resp.status_code} for {what} of {model_id!r}"
            )

    # ---- metadata ------------------------------------------------------

    def model_info(self, model_id: str, revision: str = "main") -> ModelInfo:
        url = f"{self.endpoint}/api/models/{quote(model_id, safe='/')}"
        params = {"blobs": "true"}  # blob sizes give us real weight bytes
        if revision and revision != "main":
            url = f"{url}/revision/{quote(revision, safe='')}"
        resp = self._get(url, params=params)
        self._raise_for(resp, model_id, "model info")
        try:
            data = resp.json()
        except ValueError as exc:
            raise MetadataUnavailable(f"model info for {model_id!r} was not JSON") from exc
        raw_siblings = [s for s in data.get("siblings", []) if isinstance(s, dict)]
        siblings = tuple(s.get("rfilename", "") for s in raw_siblings)
        file_sizes = {
            s["rfilename"]: int(s["size"])
            for s in raw_siblings
            if s.get("rfilename") and isinstance(s.get("size"), int)
        }
        return ModelInfo(
            model_id=model_id,
            sha=data.get("sha"),
            siblings=siblings,
            safetensors=data.get("safetensors"),
            gguf=data.get("gguf"),
            tags=tuple(data.get("tags", []) or ()),
            file_sizes=file_sizes,
            **hub_stats_from(data),
        )

    def is_gated(self, model_id: str) -> bool:
        """Whether the hub asks for an accepted licence before a download.

        The hub's ``gated`` field is ``false`` or the gating mode (``"auto"``,
        ``"manual"``); some records carry a ``gated`` tag instead.
        """
        url = f"{self.endpoint}/api/models/{quote(model_id, safe='/')}"
        resp = self._get(url)
        self._raise_for(resp, model_id, "model info")
        try:
            data = resp.json()
        except ValueError as exc:
            raise MetadataUnavailable(f"model info for {model_id!r} was not JSON") from exc
        return bool(data.get("gated")) or "gated" in (data.get("tags") or ())

    def file_json(
        self, model_id: str, filename: str, revision: str = "main"
    ) -> dict[str, Any] | None:
        """Fetch a JSON file from a repo. ``None`` when it simply is not there."""
        url = (
            f"{self.endpoint}/{quote(model_id, safe='/')}"
            f"/resolve/{quote(revision, safe='')}/{quote(filename, safe='/')}"
        )
        resp = self._get(url, allow_redirects=True)
        if resp.status_code == 404:
            return None
        self._raise_for(resp, model_id, filename)
        try:
            return resp.json()
        except ValueError as exc:
            raise MetadataUnavailable(f"{filename} of {model_id!r} was not JSON") from exc

    def config(self, model_id: str, revision: str = "main") -> dict[str, Any]:
        config = self.file_json(model_id, "config.json", revision=revision)
        if config is None:
            raise ModelNotFound(
                f"{model_id!r} has no config.json. If this is a GGUF repo, "
                "resolve the .gguf file directly."
            )
        return config

    def read_range(
        self, model_id: str, filename: str, start: int, length: int, revision: str = "main"
    ) -> bytes:
        """Byte range from a repo file. Used to read headers, never weights.

        Streams and reads at most ``length`` bytes, so a server that ignores
        the Range header cannot make this buffer a whole weight file.
        """
        if length > 64 << 20:
            raise ValueError(f"range read of {length} bytes exceeds 64 MiB")
        url = (
            f"{self.endpoint}/{quote(model_id, safe='/')}"
            f"/resolve/{quote(revision, safe='')}/{quote(filename, safe='/')}"
        )
        # identity, and the raw bytes read undecoded: a mirror answering with
        # Content-Encoding would otherwise inflate a bomb before the cap (R-5).
        headers = {
            "Range": f"bytes={start}-{start + length - 1}",
            "Accept-Encoding": "identity",
        }
        resp = self._get(url, headers=headers, allow_redirects=True, stream=True)
        try:
            self._raise_for(resp, model_id, filename)
            return resp.raw.read(length, decode_content=False)
        finally:
            resp.close()

    def search(
        self,
        query: str,
        limit: int = 50,
        *,
        author: str | None = None,
        pipeline_tag: str | None = None,
        sort: str = "downloads",
    ) -> list[dict[str, Any]]:
        if sort not in HUB_SORTS:
            raise ValueError(f"sort must be one of {', '.join(HUB_SORTS)}")
        url = f"{self.endpoint}/api/models"
        # Checked live 2026-11-20: with expand[] the hub still returns `id`
        # and exactly the fields named, so the list is the whole row.
        params: dict[str, Any] = {
            "search": query,
            "limit": str(limit),
            "sort": sort,
            "direction": "-1",
            "expand[]": list(_SEARCH_EXPAND),
        }
        if author:
            params["author"] = author
        if pipeline_tag:
            params["pipeline_tag"] = pipeline_tag
        resp = self._get(url, params=params)
        # "No such model" and "the hub would not answer" are different facts,
        # and returning [] for both makes a rate limit look like an empty
        # catalogue. A fabricated answer is worse than a raised one: the caller
        # can degrade honestly, and available_quants already catches
        # ResolverError and carries on.
        if resp.status_code == 429:
            raise MetadataUnavailable(
                "the HuggingFace hub is rate limiting this coordinator; set "
                "HF_TOKEN to raise the limit, or try again shortly"
            )
        if resp.status_code >= 500:
            raise MetadataUnavailable(
                f"the HuggingFace hub returned HTTP {resp.status_code} for a "
                f"search; nothing can be listed until it recovers"
            )
        if resp.status_code >= 400:
            return []
        try:
            data = resp.json()
        except ValueError:
            return []
        return data if isinstance(data, list) else []


#: The longest safetensors header either reader accepts. A real one is a few
#: hundred KiB; anything near this is a corrupt length prefix.
MAX_SAFETENSORS_HEADER = 200 * 1024 * 1024


def safetensors_header(blob: bytes) -> dict[str, Any]:
    """Parse a safetensors header from the first bytes of a shard.

    Layout: 8-byte little-endian header length, then that many bytes of JSON
    mapping tensor name to ``{dtype, shape, data_offsets}``.
    """
    if len(blob) < 8:
        raise MetadataUnavailable("safetensors header truncated")
    header_len = int.from_bytes(blob[:8], "little")
    if header_len <= 0 or header_len > MAX_SAFETENSORS_HEADER:
        raise MetadataUnavailable(f"implausible safetensors header length {header_len}")
    if len(blob) < 8 + header_len:
        raise MetadataUnavailable("safetensors header longer than the fetched range")
    try:
        header = json.loads(blob[8 : 8 + header_len])
    except ValueError as exc:
        raise MetadataUnavailable("safetensors header was not JSON") from exc
    if not isinstance(header, dict):
        raise MetadataUnavailable("safetensors header was not a JSON object")
    return header


def read_local_header(shard: os.PathLike | str) -> dict[str, Any]:
    """The header of a safetensors shard on local disk. Raises OSError or
    MetadataUnavailable when it cannot be read, as :func:`safetensors_header`."""
    with open(shard, "rb") as handle:
        prefix = handle.read(8)
        header_len = int.from_bytes(prefix, "little")
        if header_len <= 0 or header_len > MAX_SAFETENSORS_HEADER:
            raise MetadataUnavailable(f"implausible safetensors header length {header_len}")
        return safetensors_header(prefix + handle.read(header_len))


#: Tensor name suffixes that carry scales or packing side-data rather than
#: weights. Counting them as parameters inflates the total.
_NON_PARAMETER_SUFFIXES = (
    "_scales", ".scales", "scale_inv", ".weight_scale", ".input_scale",
    ".qzeros", ".g_idx", ".weight_shape", ".bias_scale",
)


def count_safetensors_params(header: dict[str, Any]) -> tuple[int, int]:
    """Logical parameters and stored bytes from one shard's header.

    Packed formats store several weights per element -- MXFP4 puts two 4-bit
    values in a byte, GPTQ and AWQ put eight in an int32 -- so element counts
    are unpacked back into weights. Scale and zero-point tensors are storage,
    not parameters, and are counted in the bytes but not in the total.
    """
    params = 0
    nbytes = 0
    for name, entry in header.items():
        if name == "__metadata__" or not isinstance(entry, dict):
            continue
        shape = entry.get("shape") or []
        dtype = str(entry.get("dtype", ""))
        elements = 1
        for dim in shape:
            elements *= int(dim)
        offsets = entry.get("data_offsets") or (0, 0)
        try:
            nbytes += int(offsets[1]) - int(offsets[0])
        except (IndexError, TypeError, ValueError):
            nbytes += int(elements * SAFETENSORS_ELEMENT_BYTES.get(dtype, 2))
        if any(name.endswith(suffix) or suffix in name for suffix in _NON_PARAMETER_SUFFIXES):
            continue
        if dtype == "U8" and name.endswith("_blocks"):
            params += elements * 2  # two 4-bit values per byte
        elif dtype in ("I32", "U32") and (name.endswith("qweight") or ".qweight" in name):
            params += elements * 8  # eight 4-bit values per int32
        else:
            params += elements
    return params, nbytes


#: Bytes per element for the dtype strings safetensors headers use.
SAFETENSORS_ELEMENT_BYTES: dict[str, float] = {
    "F64": 8, "I64": 8, "U64": 8,
    "F32": 4, "I32": 4, "U32": 4,
    "F16": 2, "BF16": 2, "I16": 2, "U16": 2,
    "F8_E4M3": 1, "F8_E5M2": 1, "I8": 1, "U8": 1, "BOOL": 1,
    "F4": 0.5, "U4": 0.5, "I4": 0.5,
}
