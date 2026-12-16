"""The resolver: a HuggingFace model id in, a complete ModelShape out.

Everything downstream reads these numbers. The fit calculator's memory
arithmetic and the planner's parallelism choice are both wrong if the KV head
count, the active parameter count or the quantization is wrong here, so every
field is either read from real metadata or accompanied by a warning saying it
was not.
"""

from __future__ import annotations

import dataclasses
import logging
import re
import threading

import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from backend.contracts import ModelShape, NodeProfile
from backend.contracts.quant import (
    BYTES_PER_PARAM,
    DEFAULT_DTYPE,
    bytes_per_param,
    normalize_dtype,
    quant_info,
)

from . import gguf as gguf_mod
from . import cache_layout, gguf_names, imageprobe, quant_detect, rotary, support
from . import speculators as spec_detect
from .base_layout import with_base_layout
from .cache import ShapeCache
from .config_map import Mapped, map_config, vision_config
from .hf import (
    HubClient,
    ModelInfo,
    base_model as hub_base_model,
    count_safetensors_params,
    is_hub_id,
    loaded_shards,
    read_local_header,
)
from . import weight_index
from .params import ParamBreakdown, analytic_breakdown, reconcile
from .types import (
    QuantVariant,
    MetadataUnavailable,
    ModelNotFound,
    ParamSource,
    QuantSource,
    Resolution,
    ResolverError,
    SupportVerdict,
    UnsupportedArchitecture,
)

log = logging.getLogger("resolver.probe")

#: The one error text for a local path that may not be read. It deliberately
#: does not echo the path: a model id doubles as a filesystem path, and naming
#: what was or was not found there makes the resolver an existence oracle (R3).
_LOCAL_REFUSED = (
    "local models are read only from the HuggingFace cache, the data "
    "directory or DERATE_MODEL_DIRS"
)


def local_model_roots() -> list[Path]:
    """Where a local model directory or ``.gguf`` may live: the HF cache, the
    data directory, and each entry of ``DERATE_MODEL_DIRS`` (colon-separated)."""
    from backend.core.paths import data_dir
    from backend.cluster.registry.modelcache import cache_dir

    roots: list[Path] = []
    hf = cache_dir()
    if hf is not None:
        roots.append(hf)
    roots.append(data_dir())
    for entry in os.environ.get("DERATE_MODEL_DIRS", "").split(":"):
        if entry.strip():
            roots.append(Path(entry.strip()).expanduser())
    return [r.resolve() for r in roots]


def _local_model_path(model_id: str) -> Path | None:
    """The confined on-disk path ``model_id`` names, or None when it is a hub id.

    An id that is spelled as a path (absolute, ``~``, ``.``, or a ``.gguf``
    name) and resolves outside every root raises ``ModelNotFound`` before the
    filesystem is asked whether it exists. A relative ``owner/name`` that
    happens to exist under the working directory is treated as a hub id, and
    any other id is never tested against the working directory at all: that
    test answered differently for a path that exists, an existence oracle.
    """
    candidate = Path(model_id).expanduser()
    looks_local = model_id.startswith(("/", "~", ".")) or (
        candidate.suffix.lower() == ".gguf"
    )
    if not looks_local:
        return None
    resolved = candidate.resolve()
    if not any(resolved.is_relative_to(root) for root in local_model_roots()):
        raise ModelNotFound(_LOCAL_REFUSED)
    return resolved


def _remote_code_sources(
    config: dict[str, Any], info: ModelInfo | None, files: tuple[str, ...]
) -> list[str]:
    """What in a repo ``--trust-remote-code`` would execute (R2)."""
    found: list[str] = []
    if config.get("auto_map"):
        found.append("auto_map")
    names = files or (info.siblings if info is not None else ())
    found.extend(sorted(n for n in names if n.endswith(".py")))
    return found


#: Above this, the hub's parameter tally is not believed. It has been seen to
#: count storage elements rather than logical weights on exotic 4-bit packings,
#: and being 40 percent wrong about a 70B model is not a rounding error.
_TALLY_DISAGREEMENT_LIMIT = 0.15


#: On a hub GGUF's resolution when its repository's tags could not be read:
#: the size is measured, the base model is unknown, and nothing is cached.
BASE_MODEL_UNREAD = (
    "could not reach the hub for the model this GGUF was quantized from (its "
    "repository's tags, or that model's config), so vLLM cannot be offered it "
    "until they can be read; llamacpp needs neither"
)


class ModelResolver:
    """Implements ``ResolverPort``. Safe to share; the cache is thread safe enough."""

    def __init__(
        self,
        client: HubClient | None = None,
        cache: ShapeCache | None = None,
        *,
        offline: bool = False,
        runtime_images: dict[str, str] | None = None,
    ) -> None:
        self.client = client or HubClient()
        self.cache = cache if cache is not None else ShapeCache()
        self.offline = offline or os.environ.get("DERATE_OFFLINE") == "1"
        # {runtime: container image}, from the composition root, which is the
        # only thing that knows both. Empty means the support table answers
        # from its static lists, which is the state on any machine without
        # docker -- see `start` and `imageprobe`.
        self.runtime_images = dict(runtime_images or {})

    # ---- startup -------------------------------------------------------

    def start(self) -> None:
        """Ask each runtime image what it can load. Returns immediately.

        Called by the gateway lifespan's resolver step, which is bounded by
        `startup_step_timeout_s` -- five seconds, against a container start
        that takes fifteen to thirty. So the probe runs on its own thread and
        this returns at once: a startup step that timed out would be recorded
        as degraded and, worse, would have thrown away the answer.

        Until it lands, the static tables answer. That is the same result as
        a machine with no docker, which is why nothing here waits on it.
        """
        if not self.runtime_images:
            return
        threading.Thread(
            target=self._probe_runtime_images, name="derate-imageprobe", daemon=True
        ).start()

    def _probe_runtime_images(self) -> None:
        cache_dir = self.cache.directory.parent / "runtimes"
        for runtime, image in self.runtime_images.items():
            try:
                found = imageprobe.probe(runtime, image, cache_dir=cache_dir)
            except Exception:  # pragma: no cover - probe is best effort
                found = None
            if found is None:
                log.info(
                    "runtime probe: %s (%s) not readable here, keeping the "
                    "static architecture table",
                    runtime,
                    image,
                )
                continue
            support.record_probe(found)
            log.info(
                "runtime probe: %s loads %d architectures, per %s",
                runtime,
                len(found.architectures),
                found.provenance,
            )

    # ---- ResolverPort --------------------------------------------------

    def resolve(self, model_id: str, dtype: str | None = None) -> ModelShape:
        return self.resolve_full(model_id, dtype).shape

    # ---- the full answer -----------------------------------------------

    def resolve_full(
        self,
        model_id: str,
        dtype: str | None = None,
        revision: str = "main",
        *,
        refresh: bool = False,
    ) -> Resolution:
        """Resolve a model id, a local directory, or a local ``.gguf`` file."""
        started = time.perf_counter()

        # A hub GGUF's shape and deployment carry its id with the scheme gone,
        # and a model page asks by that id: put the scheme back. Lexical, as
        # the launcher decides it -- a path has a leading sigil (3090 bed).
        if gguf_names.is_hub_gguf_blob(model_id) and not model_id.startswith("hf://"):
            model_id = "hf://" + model_id.strip()
        is_remote_gguf = model_id.startswith("hf://")
        if not is_remote_gguf:
            local = _local_model_path(model_id)
            if local is not None:
                if local.is_dir() and (local / "config.json").is_file():
                    return self._resolve_local_dir(local, dtype, started)
                if local.suffix.lower() == ".gguf":
                    # A local file needs no network, is exempt from the offline
                    # gate, and -- like ``_resolve_local_dir`` -- is never
                    # cached: caching a path on disk would go stale the moment
                    # that file was replaced or deleted.
                    return self._resolve_gguf_cached(
                        str(local), dtype, revision, started,
                        refresh=refresh, needs_network=False,
                    )
                raise ModelNotFound(_LOCAL_REFUSED)
        if is_remote_gguf:
            # An ``hf://`` reference reads the file over the network, so it is
            # gated and cached exactly like a hub config resolution below.
            return self._resolve_gguf_cached(
                model_id, dtype, revision, started,
                refresh=refresh, needs_network=True,
            )
        if not is_hub_id(model_id):
            raise ModelNotFound(
                "not a HuggingFace model id (expected owner/name) and not a "
                "model directory under an allowed root"
            )

        if not refresh:
            hit = self.cache.get(model_id, revision, dtype)
            if hit is not None:
                support.refresh_verdict(hit)
                hit.elapsed_ms = (time.perf_counter() - started) * 1000.0
                return hit

        if self.offline:
            raise MetadataUnavailable(
                f"{model_id!r} is not cached and the resolver is in offline mode"
            )

        info, config = self._fetch_metadata(model_id, revision)
        res = self._build(
            model_id=model_id,
            config=config,
            info=info,
            dtype_override=dtype,
            revision=(info.sha if info and info.sha else revision),
        )
        res.elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.cache.put(model_id, revision, dtype, res)
        if info and info.sha and info.sha != revision:
            # Also key it by commit, so a pinned resolve is an immediate hit.
            self.cache.put(model_id, info.sha, dtype, res)
        return res

    def resolve_config(
        self,
        config: dict[str, Any],
        model_id: str,
        dtype: str | None = None,
        *,
        measured_total: int | None = None,
        weight_bytes: int | None = None,
        revision: str = "inline",
    ) -> Resolution:
        """Resolve from a config dict already in hand. No network, no cache.

        The path for a config someone already fetched, and the one the offline
        tests use.
        """
        started = time.perf_counter()
        res = self._build(
            model_id=model_id,
            config=config,
            info=None,
            dtype_override=dtype,
            revision=revision,
            measured_total=measured_total,
            weight_bytes=weight_bytes,
        )
        res.elapsed_ms = (time.perf_counter() - started) * 1000.0
        return res

    def _fetch_metadata(
        self, model_id: str, revision: str
    ) -> tuple[ModelInfo | None, dict[str, Any]]:
        """Model record and config.json, fetched at the same time."""
        with ThreadPoolExecutor(max_workers=2) as pool:
            info_future = pool.submit(self._safe_model_info, model_id, revision)
            config_future = pool.submit(self.client.config, model_id, revision)
            config = config_future.result()
            info = info_future.result()
        return info, config

    def _safe_model_info(self, model_id: str, revision: str) -> ModelInfo | None:
        try:
            return self.client.model_info(model_id, revision)
        except ResolverError:
            return None  # config.json alone is enough, with warnings

    def _resolve_local_dir(self, path: Path, dtype: str | None, started: float) -> Resolution:
        import json

        config = json.loads((path / "config.json").read_text())
        measured, weight_bytes = _count_local_shards(path)
        if weight_bytes is None:
            index = path / "model.safetensors.index.json"
            if index.is_file():
                try:
                    meta = json.loads(index.read_text()).get("metadata", {})
                    weight_bytes = int(meta.get("total_size") or 0) or None
                except (OSError, ValueError):
                    weight_bytes = None
        res = self._build(
            model_id=str(path),
            config=config,
            info=None,
            dtype_override=dtype,
            revision="local",
            measured_total=measured,
            weight_bytes=weight_bytes,
            files=tuple(p.name for p in path.glob("*.py")),
            host_table_bytes=weight_index.local_table_bytes(path),
            load_file_bytes=max(
                (f.stat().st_size for n in loaded_shards(p.name for p in path.glob("*.safetensors"))
                 if (f := path / n).is_file()),
                default=0,
            ),
        )
        res.elapsed_ms = (time.perf_counter() - started) * 1000.0
        return res

    # ---- construction ---------------------------------------------------

    def _build(
        self,
        *,
        model_id: str,
        config: dict[str, Any],
        info: ModelInfo | None,
        dtype_override: str | None,
        revision: str,
        measured_total: int | None = None,
        weight_bytes: int | None = None,
        files: tuple[str, ...] = (),
        host_table_bytes: int | None = None,
        load_file_bytes: int = 0,
    ) -> Resolution:
        warnings: list[str] = []
        try:
            mapped = map_config(config)
        except KeyError as exc:
            raise UnsupportedArchitecture(
                f"cannot read a shape out of {model_id!r}: {exc}"
            ) from exc
        warnings.extend(mapped.warnings)

        weight_map = weight_index.read_weight_map(self.client, info, revision)
        warnings.extend(weight_index.drop_absent_mtp(mapped, weight_map))
        if info is not None:
            load_file_bytes = weight_index.largest_file(info, weight_map)

        remote_code = _remote_code_sources(config, info, files)
        if remote_code:
            warnings.append(
                "this repository ships Python that --trust-remote-code would "
                f"execute: {', '.join(remote_code)}"
            )

        if info is None and not model_id.startswith("/"):
            warnings.append(
                "the hub's model record could not be read; parameter counts come "
                "from the config rather than from the weight index"
            )

        sidecar = quant_detect.sidecar(self.client, config, info, revision)
        dtype, quant_source, quant_warnings = quant_detect.detect(
            config, model_id, override=dtype_override, hf_quant_config=sidecar
        )
        warnings.extend(quant_warnings)

        breakdown = analytic_breakdown(mapped, vision_config(config))
        measured, param_source, measure_warnings = self._measure_params(
            model_id, info, mapped, breakdown, dtype, measured_total
        )
        warnings.extend(measure_warnings)

        accounting = reconcile(mapped, breakdown, measured)
        warnings.extend(accounting.warnings)

        if weight_bytes is None and info is not None:
            weight_bytes = weight_index.indexed_bytes(info, weight_map) or _shard_bytes(info)
        if weight_bytes and breakdown.mtp and accounting.total_params:
            # The shards on disk include the MTP module we just excluded from
            # the parameter count. Charge bytes for what a runtime loads.
            checkpoint = accounting.total_params + breakdown.mtp
            weight_bytes = int(weight_bytes * accounting.total_params / checkpoint)
            warnings.append(
                "measured weight bytes were reduced in the same proportion, since "
                "the shards on disk carry that module too"
            )
        warnings.extend(
            _weight_byte_warnings(accounting.total_params, dtype, weight_bytes)
        )

        shape = _shape_from(model_id, mapped, accounting, dtype)
        if not dtype_override:  # an override describes some other checkpoint
            kv_dtype, kv_warnings = quant_detect.declared_kv_cache_dtype(config, sidecar)
            shape = dataclasses.replace(shape, kv_cache_dtype=kv_dtype)
            warnings.extend(kv_warnings)
        if mapped.qwen4_cache is not None:
            tables = host_table_bytes
            if tables is None:
                tables = weight_index.host_table_bytes(self.client, info, weight_map, revision)
            if tables:
                shape = dataclasses.replace(shape, host_table_bytes=tables)
            else:
                warnings.append(
                    "the n-gram PLE tables could not be measured from the shard "
                    "headers, so they are charged to the GPU; on a discrete card "
                    "that overstates the footprint"
                )
        verdict = support.build_verdict(mapped.architectures, dtype)
        warnings.extend(support.why_not(verdict))

        # After the weight-byte adjustment above, never before: the MTP option's
        # cost is the exact inverse of the subtraction on line 299, so it has to
        # be derived from the figure that subtraction produced.
        speculators = spec_detect.detect(
            mapped,
            breakdown,
            total_params=accounting.total_params,
            weight_bytes=weight_bytes,
            bytes_per_param=shape.bytes_per_param(),
        )

        return Resolution(
            shape=shape,
            revision=revision,
            param_source=param_source,
            quant_source=quant_source,
            support=verdict,
            warnings=warnings,
            weight_bytes=weight_bytes,
            architectures=mapped.architectures,
            model_type=mapped.model_type,
            config_model_type=_usable_model_type(config.get("model_type")),
            target_model_type=mapped.target_model_type,
            max_position_embeddings=mapped.max_position_embeddings,
            rope_scaling=mapped.rope_scaling,
            rope_theta=mapped.rope_theta,
            load_file_bytes=load_file_bytes,
            param_breakdown=breakdown.as_dict(),
            speculators=speculators,
            draft_block_size=_dflash_block_size(mapped.architectures, config),
            resolved_at=time.time(),
            remote_code=bool(remote_code),
        )

    def _measure_params(
        self,
        model_id: str,
        info: ModelInfo | None,
        mapped: Mapped,
        breakdown: ParamBreakdown,
        dtype: str,
        measured_total: int | None,
    ) -> tuple[int | None, ParamSource, list[str]]:
        """Get the real parameter count. Never a formula when a weight file can say."""
        warnings: list[str] = []
        analytic = breakdown.total_with_mtp

        if measured_total:
            return measured_total, ParamSource.SAFETENSORS_HEADERS, warnings

        tally = info.safetensors_total() if info else None
        if tally:
            drift = abs(tally - analytic) / analytic if analytic else 0.0
            if drift <= _TALLY_DISAGREEMENT_LIMIT:
                return tally, ParamSource.HUB_SAFETENSORS_INDEX, warnings

            # The two disagree. Shard bytes are the tie-breaker: they are a
            # measurement neither figure can argue with. The hub's tally counts
            # packed storage elements on some 4-bit formats, and the analytic
            # model cannot describe a network whose layers differ from each
            # other, so either one can be the wrong one.
            shard_bytes = _shard_bytes(info)
            implied = shard_bytes / bytes_per_param(dtype) if shard_bytes else None
            if implied:
                if abs(tally - implied) <= abs(analytic - implied):
                    warnings.append(
                        f"the config-derived estimate of {analytic / 1e9:.1f}B "
                        f"parameters disagrees with the hub's {tally / 1e9:.1f}B; "
                        f"{shard_bytes / 1024**3:.0f} GiB of shards at {dtype} back "
                        "the hub, which was used"
                    )
                    return tally, ParamSource.HUB_SAFETENSORS_INDEX, warnings
                warnings.append(
                    f"the hub counts {tally / 1e9:.1f}B parameters where the config "
                    f"describes {analytic / 1e9:.1f}B; {shard_bytes / 1024**3:.0f} GiB "
                    f"of shards at {dtype} back the config, which was used"
                )
                return None, ParamSource.CONFIG_ESTIMATE, warnings

            # No bytes to arbitrate with. Take the larger: over-stating the
            # footprint costs a refusal, under-stating it costs an OOM.
            if tally > analytic:
                warnings.append(
                    f"the hub counts {tally / 1e9:.1f}B parameters where the config "
                    f"describes {analytic / 1e9:.1f}B, and nothing could arbitrate; "
                    "took the larger"
                )
                return tally, ParamSource.HUB_SAFETENSORS_INDEX, warnings
            warnings.append(
                f"the hub counts {tally / 1e9:.1f}B parameters where the config "
                f"describes {analytic / 1e9:.1f}B, and nothing could arbitrate; "
                "took the larger, which is the config figure"
            )

        # No usable tally. Try the index's byte total before giving up on
        # measurement entirely: shard bytes divided by bytes per parameter is
        # still a measurement, just a coarser one.
        if info is not None and info.has_file("model.safetensors.index.json"):
            shard_bytes = _shard_bytes(info)
            if shard_bytes:
                per_param = bytes_per_param(dtype)
                estimate = int(shard_bytes / per_param)
                # Tighter than the tally test: shard bytes include block scales
                # and any tensor the repo left wide, so this only stands in when
                # it corroborates the config rather than contradicting it.
                drift = abs(estimate - analytic) / analytic if analytic else 1.0
                if drift <= 0.05:
                    warnings.append(
                        "parameter count derived from shard bytes divided by "
                        f"{per_param} bytes per parameter"
                    )
                    return estimate, ParamSource.INDEX_TOTAL_SIZE, warnings

        return None, ParamSource.CONFIG_ESTIMATE, warnings

    # ---- GGUF -----------------------------------------------------------

    def _resolve_gguf_cached(
        self,
        model_id: str,
        dtype: str | None,
        revision: str,
        started: float,
        *,
        refresh: bool,
        needs_network: bool,
    ) -> Resolution:
        """``resolve_gguf_full`` behind the same cache and offline gate as a
        hub config resolution, so a repeat ``hf://`` resolve is a cache hit
        rather than a fresh Range-read, and offline mode never reaches the
        network for one that is not already cached.

        A local file takes neither the cache nor the offline gate: it needs no
        network, and unlike an ``hf://`` blob (immutable once fetched -- the
        whole reason it is safe to cache), a path on disk can be replaced or
        deleted out from under a long-lived resolver. Caching it would serve a
        stale shape for up to the TTL after a replacement, or silently keep
        "resolving" a file that no longer exists; re-reading the header is the
        exact behavior ``_resolve_local_dir`` already keeps for a config
        directory, and a header-only read is cheap enough that there is
        nothing to save by memoizing it.
        """
        if not needs_network:
            res = self.resolve_gguf_full(model_id, dtype=dtype)
            res.elapsed_ms = (time.perf_counter() - started) * 1000.0
            return res

        if not refresh:
            hit = self.cache.get(model_id, revision, dtype)
            if hit is not None:
                support.refresh_verdict(hit)
                hit.elapsed_ms = (time.perf_counter() - started) * 1000.0
                return hit

        if self.offline:
            raise MetadataUnavailable(
                f"{model_id!r} is not cached and the resolver is in offline mode"
            )

        res = self.resolve_gguf_full(model_id, dtype=dtype)
        res.elapsed_ms = (time.perf_counter() - started) * 1000.0
        # The blob cannot change, but a base model missing because the hub
        # failed is a failed request, not a fact about the file: cached, it
        # would refuse vLLM for the whole TTL after the hub came back.
        if BASE_MODEL_UNREAD not in res.warnings:
            self.cache.put(model_id, revision, dtype, res)
        return res

    def resolve_gguf(self, path: str) -> ModelShape:
        return self.resolve_gguf_full(path).shape

    def resolve_gguf_full(self, path: str, dtype: str | None = None) -> Resolution:
        """Read a GGUF header, local or on the hub as ``hf://repo/file.gguf``.

        This is the public entry point below ``resolve_full``'s cache and
        offline gate, so a caller reaching it directly for a remote blob gets
        the same offline honesty rather than a bypass: an uncached ``hf://``
        path still raises instead of opening a socket. ``resolve_full`` already
        checks this before it ever calls in here; the check is repeated so a
        direct call carries the same guarantee.
        """
        started = time.perf_counter()
        name = path
        if path.startswith("hf://"):
            if self.offline:
                raise MetadataUnavailable(
                    f"{path!r} is not cached and the resolver is in offline mode"
                )
            repo_file = path[len("hf://") :]
            parts = repo_file.split("/")
            if len(parts) < 3:
                raise ModelNotFound(f"expected hf://owner/repo/file.gguf, got {path!r}")
            repo = "/".join(parts[:2])
            filename = "/".join(parts[2:])
            if not is_hub_id(repo) or ".." in parts[2:] or "" in parts[2:]:
                raise ModelNotFound("expected hf://owner/repo/file.gguf")
            name = f"{repo}/{filename}"

            def read(file: str) -> gguf_mod.GGUFHeader:
                return gguf_mod.read_header(gguf_mod.RangeReader(
                    lambda start, length: self.client.read_range(repo, file, start, length)
                ))

            header = gguf_mod.read_whole(read, filename, name)
        else:
            local = _local_model_path(path)
            if local is None or not local.is_file():
                raise ModelNotFound(_LOCAL_REFUSED)
            name = str(local)

            def read(file: str) -> gguf_mod.GGUFHeader:
                part = _local_model_path(file)  # every part confined as the named one is
                if part is None or not part.is_file():
                    raise ModelNotFound(f"{file} is part of the split GGUF {name} and is not beside it")
                return gguf_mod.read_gguf_file(str(part))

            # The parts are named beside the path as given: in the HF cache each
            # is a symlink into blobs/, where the names are hashes.
            header = gguf_mod.read_whole(read, str(Path(path).expanduser()), name)

        res = _resolution_from_gguf(header, name, dtype)
        if path.startswith("hf://"):
            try:
                base, projector = self._gguf_repo_facts(repo, filename)
            except ResolverError as exc:  # the size is read; a missing base is vLLM's refusal, not a failed resolve
                log.warning("could not read %s's tags for its base model: %s", repo, exc)
                base, projector = None, None
                res.warnings.append(BASE_MODEL_UNREAD)
            try:
                base_type = self._base_model_type(base) if base else None
            except MetadataUnavailable as exc:  # the hub, not the base: re-read later
                log.warning("could not read %s's config for its model_type: %s", base, exc)
                base_type = ""
                res.warnings.append(BASE_MODEL_UNREAD)
            res.shape = dataclasses.replace(
                res.shape, base_model=base, gguf_projector=projector, base_model_type=base_type,
            )
            if base:
                based = with_base_layout(self.client, res.shape, base)
                if based is not res.shape:
                    # The header's reading no longer prices anything; its
                    # sentences would describe a layout nobody charged.
                    header_notes = set(cache_layout.from_gguf(
                        header, num_layers=res.shape.num_layers, head_dim=res.shape.head_dim or 0,
                    ).warnings)
                    res.warnings = [w for w in res.warnings if w not in header_notes]
                    res.shape = based
            support.refresh_verdict(res)  # vLLM's verdict turns on the base's type
        res.elapsed_ms = (time.perf_counter() - started) * 1000.0
        return res

    def base_model_type(self, base: str) -> str:
        """`_base_model_type`, remembered for this process: a ladder asks it
        once per distinct base its GGUF rows name. A hub outage is not kept."""
        memo = self.__dict__.setdefault("_base_types", {})
        if base not in memo:
            memo[base] = self._base_model_type(base)
        return memo[base]

    def _base_model_type(self, base: str) -> str:
        """The base model's `model_type`, which vllm-gguf-plugin keys on; ""
        when no plausible one can be read. The base is whatever repository a
        GGUF's tags name, so its config is a stranger's file: anything but a
        short identifier is no answer, not text for the refusal."""
        try:
            config = self.client.config(base)
        except MetadataUnavailable:
            raise  # the hub is down, not the base unreadable: the caller does not cache
        except ResolverError as exc:  # gated or gone: an answer, kept
            log.warning("could not read %s's config for its model_type: %s", base, exc)
            return ""
        found = _usable_model_type(config.get("model_type") if isinstance(config, dict) else None)
        if not found:
            log.warning("%s's config.json names no usable model_type", base)
        return found

    def _gguf_repo_facts(self, repo: str, filename: str) -> tuple[str | None, str | None]:
        """What a GGUF on vLLM needs from its repository, from one hub read:
        `hf.base_model` of its tags -- None when they name no single base,
        which vLLM then refuses rather than guesses at, and a repo that names
        ITSELF has no config.json to give `--tokenizer` and is no base -- and
        `gguf_names.projector_beside` of its files. Raises `ResolverError`
        when the hub cannot be asked."""
        info = self.client.model_info(repo)
        base = hub_base_model(info.tags)
        if base is not None and base.lower() == repo.lower():
            base = None
        return base, gguf_names.projector_beside(filename, info.siblings)

    # ---- support ---------------------------------------------------------

    def supported_by(self, shape: ModelShape, runtime: str) -> tuple[bool, str]:
        """Whether a runtime can load this shape, architecture and quant both.

        ``ModelShape`` carries no architecture field, so the architecture comes
        from the cached resolution for this model id when there is one.
        """
        architectures = self._architectures_for(shape)
        return support.evaluate_runtime(
            runtime, architectures, shape.dtype, getattr(shape, "base_model_type", None), shape.model_id
        ).as_tuple()

    def supported_on(
        self, shape: ModelShape, runtime: str, nodes: list[NodeProfile]
    ) -> tuple[bool, str]:
        """As ``supported_by``, and also whether these nodes can run the quant."""
        ok, reason = self.supported_by(shape, runtime)
        if not ok:
            return False, reason
        quant_ok, problems = support.check_nodes(shape.dtype, nodes)
        if not quant_ok:
            return False, "; ".join(problems)
        if problems:
            return True, f"{reason}; {'; '.join(problems)}"
        return True, reason

    def modality_of(self, shape: ModelShape) -> str:
        """Which endpoint family this model answers on: "text" for anything
        this build does not recognise as speech.

        Same architecture lookup as ``supported_by``, and the same limitation:
        a shape that was never resolved here reports no architecture and
        therefore reads as text, which is the safe default -- it means the
        model is offered on the routes it always was.
        """
        return support.modality_for(self._architectures_for(shape))

    def support_verdict(self, shape: ModelShape) -> SupportVerdict:
        return support.build_verdict(
            self._architectures_for(shape), shape.dtype, getattr(shape, "base_model_type", None), shape.model_id
        )

    def _architectures_for(self, shape: ModelShape) -> tuple[str, ...]:
        """The architecture for a shape, from whatever resolution produced it.

        ``ModelShape`` has no architecture field, so this reaches back into the
        cache. A shape that was never resolved here -- a fixture, say -- reports
        no architecture, and the support check says unverified rather than
        inventing a verdict.
        """
        # A hub GGUF is cached under the ``hf://`` spelling it was resolved by,
        # and its shape carries the id with the scheme gone -- so asking only
        # by `model_id` missed every one, and each read "no architecture on
        # record" and was refused on every runtime, llama.cpp included.
        ids = [shape.model_id]
        if gguf_names.is_hub_gguf_blob(shape.model_id):
            ids.append("hf://" + shape.model_id)
        for model_id in ids:
            for dtype in (None, shape.dtype):
                cached = self.cache.get(model_id, "main", dtype)
                if cached is not None and cached.architectures:
                    return cached.architectures
        return ()

    # ---- quantization variants -------------------------------------------

    #: Suffixes a quantizer appends to a repository name. Stripped from both
    #: sides of a comparison so a repo differing only by its quantization is
    #: recognised as the same model, and one differing by anything else is not.
    _QUANT_SUFFIXES = (
        "-GGUF", "-AWQ", "-GPTQ", "-FP8", "-FP4", "-bnb-4bit", "-INT4", "-INT8",
        "-NVFP4", "-MXFP4", "-4bit", "-8bit",
    )

    #: How many GGUF repositories to open for one model. Each one costs a
    #: model-info round trip, and the tail of a hub search for a popular model
    #: is other people's re-uploads of the same quantizations. Six covers the
    #: publishers who actually maintain distinct ladders -- Unsloth, bartowski,
    #: mradermacher, lmstudio-community and a couple of others -- without
    #: turning one click into thirty requests.
    _MAX_GGUF_REPOS = 6

    #: How many GGUF headers one ``quant_variants`` call may read.
    #:
    #: Scoped to the whole enumeration, not to each repository: six repos at
    #: three probes each would be eighteen multi-second ranged reads, which is
    #: the 20s timeout again with extra steps. A probe costs one or more 4 MiB
    #: ranged reads because ``read_header`` walks every KV pair to reach
    #: ``general.file_type``, and a tokenizer with 151k entries sits in front
    #: of it -- measured at 2.4-3.3s per file against the live hub.
    #:
    #: Three is enough for a repo that ships one or two oddly-named builds and
    #: not enough to blow the budget on a repo where nothing parses. When it is
    #: spent the remaining files are priced at the default and SAY SO -- the
    #: note must never claim a header could not be read when it was never read.
    _MAX_HEADER_PROBES = 3

    #: How many sibling quantization repositories one ``quant_variants`` call
    #: may SIZE.
    #:
    #: A ``repo_name``/``tags`` variant is built from a search hit, and a search
    #: hit carries no file list -- so until this budget existed those rows went
    #: out with ``file_bytes=None``, which the capacity ladder then priced from
    #: the dtype formula and reported as a confident verdict. On
    #: ``Qwen/Qwen3.8-Flash-Next`` that read 47.3 GiB per rank against a real
    #: 111.8: 2.4x, in the direction that turns a refusal into an invitation.
    #:
    #: Unlike a GGUF header probe this is cheap -- one model-info round trip,
    #: the same call ``_resolve`` already makes, with blob sizes already in the
    #: response. Measured against the live hub on the six launchable siblings
    #: of that model: 0.07-0.16s each, 0.32s for all six. Eight covers every
    #: model in the corpus with room over, and the probes run concurrently, so
    #: the wall clock is one round trip rather than eight.
    _MAX_SIZE_PROBES = 8

    @staticmethod
    def _looks_like_gguf_repo(hit_id: str, tags: tuple[str, ...] | list[str]) -> bool:
        """Does this search hit ship GGUF files?

        ``endswith("gguf")`` was too strict in both directions publishers
        actually deviate: ``-GGUF-v2`` and ``-gguf-imatrix`` are ordinary GGUF
        repositories whose names carry a qualifier after the format, and the
        hub tags them all ``gguf`` regardless of what the name does. Ask the
        tag first and fall back to the name as a token.
        """
        if any(str(t).strip().lower() == "gguf" for t in tags):
            return True
        return "gguf" in re.split(r"[-_./\s]+", hit_id.lower())

    #: Qualifiers a requantizer appends *after* the format, to say this is its
    #: second go at the same weights: ``-GGUF-v2``, ``-gguf-imatrix``,
    #: mradermacher's ``-i1-GGUF``.
    _BUILD_QUALIFIER_RE = re.compile(r"[-_.](?:v\d+(?:\.\d+)?|i1|imatrix|imat)$", re.IGNORECASE)

    @classmethod
    def _quant_stem(cls, model_id: str) -> str:
        """A repository name reduced to the model it quantizes."""
        name = model_id.split("/")[-1]
        saw_format = False
        changed = True
        while changed:
            changed = False
            # A build qualifier only counts in the company of a format suffix,
            # on either side of it: "Widget-7B-GGUF-v2" and mradermacher's
            # "Widget-7B-i1-GGUF" are both somebody's second pass at the same
            # weights. A bare "-v0.2" is a different model, and collapsing
            # Mistral-7B-Instruct-v0.2 into -v0.1 would offer one model as a
            # build of the other -- the confusion the exact-match guard exists
            # to prevent.
            match = cls._BUILD_QUALIFIER_RE.search(name)
            if match:
                stripped = name[: match.start()]
                exposes = any(stripped.upper().endswith(s.upper()) for s in cls._QUANT_SUFFIXES)
                if stripped and (exposes or saw_format):
                    name = stripped
                    changed = True
                    continue
            for suffix in cls._QUANT_SUFFIXES:
                if name.upper().endswith(suffix.upper()) and len(name) > len(suffix):
                    name = name[: -len(suffix)]
                    saw_format = True
                    changed = True
        return name.lower().replace("-", "").replace("_", "").replace(".", "")

    def available_quants(self, model_id: str) -> list[str]:
        """Quantization schemes obtainable for this model, this repo included.

        The scheme keys only. :meth:`quant_variants` is the richer answer and
        this is now derived from it, so the two can never disagree about what
        exists.
        """
        return sorted({v.dtype for v in self.quant_variants(model_id)})

    def search_models(
        self,
        query: str,
        limit: int = 40,
        *,
        author: str | None = None,
        pipeline_tag: str | None = None,
        sort: str = "downloads",
    ) -> list[dict]:
        """Hub search hits, trimmed, and deliberately unresolved.

        Resolving here would be one network round trip per row per keystroke.
        The caller gets names and popularity and nothing that claims to be a
        shape; whoever wants a shape asks for one model.

        Raises rather than returning ``[]`` when the hub refused us -- "no
        results" and "rate limited" are different answers and the screen has to
        be able to say which.
        """
        if self.offline:
            raise MetadataUnavailable(
                "the resolver is offline; the hub cannot be searched"
            )
        filters = {
            k: v for k, v in (("author", author), ("pipeline_tag", pipeline_tag)) if v
        }
        hits = self.client.search(query, limit=limit, sort=sort, **filters)
        out: list[dict] = []
        for hit in hits:
            model_id = str(hit.get("id") or hit.get("modelId") or "")
            if not model_id or "mlx" in model_id.lower():
                continue
            tags = [str(t) for t in (hit.get("tags") or ())]
            out.append(
                {
                    "model_id": model_id,
                    "downloads": hit.get("downloads"),
                    "likes": hit.get("likes"),
                    "pipeline_tag": hit.get("pipeline_tag"),
                    "last_modified": hit.get("lastModified"),
                    "trending_score": hit.get("trendingScore"),
                    "gated": hit.get("gated"),
                    "tags": tags[:12],
                    # A guess from the name, offered as one. Cheap, and it is
                    # what lets a list show "-AWQ" and "-GGUF" apart without a
                    # resolve per row.
                    "quant_hint": quant_detect.from_name(model_id),
                    # No shape here. The wire says so rather than leaving the
                    # client to infer it from missing keys.
                    "resolved": False,
                }
            )
        return out

    def hub_stats(self, model_id: str) -> dict | None:
        """Downloads, likes, licence and the rest of the hub's own record.

        None when offline or for a local path; the hub's errors propagate and
        the caller degrades them to null.
        """
        if self.offline or model_id.startswith(("/", ".", "hf://")):
            return None
        info = self.client.model_info(model_id)
        return {
            "downloads": info.downloads,
            "likes": info.likes,
            "last_modified": info.last_modified,
            "license": info.license,
            "gated": info.gated,
            "pipeline_tag": info.pipeline_tag,
        }

    def quant_variants(self, model_id: str) -> list[QuantVariant]:
        """Every obtainable set of weights, with what it costs and where it is.

        Names are the only signal most quantizers leave, so this is a shortlist
        to offer a person, not a promise that each one loads. That caveat is
        carried on every variant rather than left in this docstring, because it
        has to reach the screen.

        Two things this does that the old scheme-key version could not. It
        keeps the repository each scheme came from, without which a variant is
        not launchable -- a quantization is a different repo, not a flag. And
        when the model id is itself a GGUF repo, it enumerates that repo's own
        files, which is the case Unsloth's entire catalogue consists of and the
        one that otherwise resolves to a single confident ``bf16`` read out of
        a leftover ``config.json``.
        """
        variants: list[QuantVariant] = []
        seen: set[tuple[str, str | None]] = set()

        def add(variant: QuantVariant) -> None:
            key = (variant.repo_id, variant.gguf_file)
            if key not in seen:
                seen.add(key)
                variants.append(variant)

        # Enumerate this repository's own files first. A GGUF repository is the
        # common case in a quantization catalogue and it changes what the repo
        # id itself means, so the "self" entry below has to be built knowing the
        # answer.
        # One header-read budget for this whole call, spent across this
        # repository and every GGUF repo the search below opens. A list so the
        # callee can decrement it. Per-repo budgets would be _MAX_GGUF_REPOS
        # times larger, which is the timeout this exists to prevent.
        budget = [self._MAX_HEADER_PROBES]

        # A hub blob (`owner/repo/file.gguf`) names one file, not a repository
        # to list: its own row is built from the file below.
        blob = model_id.strip().removeprefix("hf://")
        blob = blob if gguf_names.is_hub_gguf_blob(blob) else ""
        own_files: list[QuantVariant] = []
        if not self.offline and not blob:
            own_files = self._gguf_file_variants(model_id, add_to=None, budget=budget)

        try:
            res = self.resolve_full(model_id)
            is_collection = bool(own_files)
            if blob:
                # A hub blob names one file, so its own row is that file's row:
                # launchable, `launchId` giving hf://repo/file back. Built as a
                # repository it read "can't be loaded by vllm" on the page of
                # a GGUF vLLM was serving (3090 bed, 2026-12-10).
                repo, _, file = blob.partition("/")[2].partition("/")
                add(QuantVariant(
                    dtype=res.shape.dtype, label=res.shape.dtype.upper(),
                    repo_id=blob.split("/")[0] + "/" + repo, source="self", gguf_file=file,
                    file_bytes=res.weight_bytes, launchable=True, note="this file",
                    gguf_architecture=(res.architectures or (None,))[0],
                    gguf_base=res.shape.base_model, gguf_projector=res.shape.gguf_projector,
                ))
            else:
                add(
                    QuantVariant(
                        dtype=res.shape.dtype,
                        label=res.shape.dtype,
                        repo_id=model_id,
                        source="self",
                        file_bytes=res.weight_bytes,
                        load_file_bytes=res.load_file_bytes,
                        # A repository that ships nothing but .gguf files is not
                        # launchable by its own id, whatever its config.json says.
                        # These repos keep the original config, so torch_dtype reads
                        # "bfloat16" and the repo resolves to a confident bf16 that
                        # is not a set of weights anything here could load. That is
                        # the single most misleading answer this resolver can give
                        # about a quantization catalogue, so it is refused here
                        # rather than left for a launch to discover.
                        #
                        # Unchanged by the arrival of a llama.cpp runtime, and the
                        # reason is worth keeping straight: the refusal was never
                        # "nothing loads this format", it was "this id does not
                        # name a set of weights". A repository holding nine
                        # quantizations still does not. The file-level rows are
                        # the launchable ones now.
                        launchable=(
                            not is_collection
                            and quant_info(res.shape.dtype).family != "gguf"
                        ),
                        note=(
                            f"this repository ships {len(own_files)} quantizations; "
                            "choose one of them rather than the repository itself"
                            if is_collection
                            else "the repository as it stands"
                        ),
                    )
                )
        except ResolverError:
            pass

        for variant in own_files:
            add(variant)

        if self.offline:
            return _shared_gguf_architecture(variants)

        stem = model_id.split("/")[-1]
        for suffix in self._QUANT_SUFFIXES:
            if stem.upper().endswith(suffix.upper()):
                stem = stem[: -len(suffix)]
        try:
            hits = self.client.search(stem, limit=60)
        except ResolverError:
            return _shared_gguf_architecture(variants)

        needle = self._quant_stem(model_id)
        gguf_repos: list[tuple[int, str]] = []
        for hit in hits:
            hit_id = str(hit.get("id") or hit.get("modelId") or "")
            if not hit_id or hit_id == model_id:
                continue
            lowered = hit_id.lower()
            # Substring matching is too loose to decide what is a variant of
            # what. Searching "Qwen3-30B-A3B" returns Qwen3-30B-A3B-Thinking-2507
            # and -Instruct-2507, whose names contain the stem but which are
            # different models -- offering them as quantizations would present a
            # 21 GB download as a smaller build of the thing you asked for. So
            # the hit has to reduce to exactly the stem once its own quantization
            # suffix is removed.
            if needle and self._quant_stem(hit_id) != needle:
                continue
            if "mlx" in lowered:
                continue  # Apple silicon format; nothing in this cluster loads it
            downloads = hit.get("downloads")
            downloads = int(downloads) if isinstance(downloads, int) else None
            if self._looks_like_gguf_repo(hit_id, hit.get("tags") or ()):
                # Ordered by popularity below rather than by the order the hub
                # happened to return them, so a truncated list keeps the
                # ladders people actually use.
                gguf_repos.append((downloads if downloads is not None else -1, hit_id))
            key = quant_detect.from_name(hit_id)
            if key:
                add(
                    QuantVariant(
                        dtype=key,
                        label=hit_id.split("/")[-1],
                        repo_id=hit_id,
                        source="repo_name",
                        downloads=downloads,
                        launchable=quant_info(key).family != "gguf",
                        note=(
                            "scheme read from the repository name; open it and "
                            "choose a .gguf build, which is what a launch needs "
                            "to name"
                            if quant_info(key).family == "gguf"
                            else "scheme read from the repository name"
                        ),
                    )
                )
                continue
            for tag in hit.get("tags", []) or ():
                key = normalize_dtype(str(tag))
                if key and key in BYTES_PER_PARAM:
                    add(
                        QuantVariant(
                            dtype=key,
                            label=hit_id.split("/")[-1],
                            repo_id=hit_id,
                            source="tags",
                            downloads=downloads,
                            launchable=quant_info(key).family != "gguf",
                            note=(
                                f"scheme read from the repository tag {tag!r}; "
                                "open it and choose a .gguf build, which is "
                                "what a launch needs to name"
                                if quant_info(key).family == "gguf"
                                else f"scheme read from the repository tag {tag!r}"
                            ),
                        )
                    )
                    break

        gguf_repos.sort(key=lambda pair: pair[0], reverse=True)
        for _, repo in gguf_repos[: self._MAX_GGUF_REPOS]:
            self._gguf_file_variants(repo, add_to=add, budget=budget)
        return self._size_launchable(_shared_gguf_architecture(variants))

    def _size_launchable(self, variants: list[QuantVariant]) -> list[QuantVariant]:
        """Measure the shards of every launchable variant that has no size yet.

        A variant built from a search hit knows its repository and nothing
        about its files, and a launchable row with no size is the one thing
        this module must not emit: the capacity ladder prices an absent
        ``file_bytes`` from the dtype formula and answers with a full-
        confidence verdict, so "we never looked" reaches the screen as "loads
        with 54.7 GiB to spare".

        Sized here rather than at the point each variant is built, because the
        search loop yields duplicates and dedupes them through ``add`` -- one
        probe per surviving repository, not one per hit.

        A probe that fails leaves ``file_bytes`` ``None``. Gated repositories,
        429s and hub outages are ordinary here and must degrade to "not sized",
        never fail the enumeration; ``capacity_api`` is what turns the
        remaining absence into a refusal.
        """
        if self.offline:
            return variants

        wanted = [
            index
            for index, v in enumerate(variants)
            if v.launchable and v.file_bytes is None and v.gguf_file is None
        ]
        if not wanted:
            return variants
        wanted = wanted[: self._MAX_SIZE_PROBES]

        def measure(index: int) -> tuple[int, ModelInfo | None]:
            return index, self._safe_model_info(variants[index].repo_id, "main")

        # One round trip each, run together: eight sequential hub calls is the
        # 20s ladder timeout again with extra steps.
        with ThreadPoolExecutor(max_workers=min(4, len(wanted))) as pool:
            measured = list(pool.map(measure, wanted))

        for index, info in measured:
            if info is None:
                continue
            total = _shard_bytes(info)
            if not total:
                continue
            # The same rule the GGUF path follows: a size is the sum of a named
            # set of files, so the count travels with it. Without this a row
            # reports 123.6 GiB beside a shard count of 1 and the two disagree
            # about what is being described.
            shards = loaded_shards(info.file_sizes)
            variants[index] = dataclasses.replace(
                variants[index],
                file_bytes=total,
                shard_count=len(shards) or 1,
                shard_files=tuple(shards),
                load_file_bytes=weight_index.largest_file(info, None),
            )
        return variants

    def _dtype_from_header(self, repo_id: str, filename: str) -> str | None:
        """The scheme a GGUF declares about itself, or ``None``.

        Costs one ranged read of a few KiB -- the metadata block, never the
        weights -- so it is spent only on files whose name refused to say.
        Every failure degrades to ``None``: an unreadable header is a reason to
        show the file with a caveat, not a reason to hide it.
        """
        if self.offline:
            return None
        try:
            reader = gguf_mod.RangeReader(
                lambda start, length: self.client.read_range(repo_id, filename, start, length)
            )
            header = gguf_mod.read_header(reader)
            return gguf_mod.dominant_file_type(header) or gguf_mod.dominant_tensor_type(header)
        except Exception:
            return None

    def _gguf_file_variants(
        self, repo_id: str, add_to=None, budget: list[int] | None = None
    ) -> list[QuantVariant]:
        """One variant per quantization in a GGUF repo, sized from the hub.

        Shards are summed, not listed. ``unsloth/Qwen3-30B-A3B-GGUF`` ships its
        BF16 build as ``...-00001-of-00002.gguf`` plus ``...-00002-of-00002.gguf``;
        drawn as two rows they would be two variants that are each too small to
        be the model, and picking either would download half of it.

        Two things a listing must not do, both of which this used to do. It must
        not offer files that are not weights -- a repository's vision projector
        and its importance matrix live in the same folder under the same
        extension. And it must not drop a real quantization because its name is
        unfashionable: a ``.gguf`` says what it is in its own header, so a name
        that parses to nothing is a reason to read the file, not to pretend it
        is absent.

        ``budget`` is a one-element list of remaining header reads, shared
        across every repository in one ``quant_variants`` call. ``None`` means
        unlimited, which is what a direct caller gets.
        """
        try:
            info = self.client.model_info(repo_id)
        except ResolverError:
            return []

        # Every file in a repository is one model, so the hub's one reading
        # of `general.architecture` speaks for all of them.
        arch = (info.gguf or {}).get("architecture")
        arch = arch.strip().lower() if isinstance(arch, str) and arch.strip() else None
        base = hub_base_model(info.tags)
        base = None if base is not None and base.lower() == repo_id.lower() else base
        grouped: dict[str, dict] = {}
        for filename in info.gguf_files():
            if not gguf_names.is_weight_file(filename):
                continue
            stem = gguf_names.variant_stem(filename)
            family = gguf_names.shard_family(filename)
            entry = grouped.setdefault(
                stem,
                {
                    "dtype": quant_detect.from_name(filename),
                    "token": gguf_names.quant_token(filename),
                    "first": None,
                    "any": filename,
                    "files": [],
                    "bytes": 0,
                    "measured": False,
                    "shards": 0,
                    "expected": family[2] if family else 1,
                },
            )
            entry["shards"] += 1
            entry["files"].append(filename)
            # Shard one carries the header. For a single-file quantization
            # that is the file itself.
            if family is None or family[1] == 1:
                entry["first"] = filename
            size = info.file_sizes.get(filename)
            if isinstance(size, int) and size > 0:
                entry["bytes"] += size
                entry["measured"] = True

        out: list[QuantVariant] = []
        for stem, entry in sorted(grouped.items()):
            first = entry["first"] or entry["any"]
            label = entry["token"]
            if not label:
                label = stem.rsplit("/", 1)[-1]
                if label.lower().endswith(".gguf"):
                    label = label[: -len(".gguf")]

            notes = ["one file inside a GGUF repository; size is measured, not estimated"]
            dtype = entry["dtype"]
            if not dtype:
                # Two different failures, and they must not share a sentence.
                # A spent budget means the header was never opened; saying it
                # "could not be read" would report a measurement that was never
                # attempted.
                spent = budget is not None and budget[0] <= 0
                if not spent:
                    if budget is not None:
                        budget[0] -= 1
                    dtype = self._dtype_from_header(repo_id, first)
                if dtype:
                    notes.append("scheme read from the file's own header, not its name")
                elif spent:
                    dtype = DEFAULT_DTYPE
                    notes.append(
                        "the name says nothing and this enumeration had already "
                        "spent its header-read budget, so the file was not "
                        f"opened; priced at {DEFAULT_DTYPE}, which over-charges "
                        "rather than under-charges"
                    )
                else:
                    # Charged at the default rather than at a guess. The
                    # measured size is still the honest number beside it.
                    dtype = DEFAULT_DTYPE
                    notes.append(
                        "the name says nothing and the header could not be "
                        f"read; priced at {DEFAULT_DTYPE}, which over-charges "
                        "rather than under-charges"
                    )

            shards, expected = entry["shards"], entry["expected"]
            if expected > 1:
                notes.append(f"{shards} of {expected} shards, summed")
                if shards != expected:
                    notes.append(
                        "the repository is missing part of this set; the size "
                        "below is what is actually published"
                    )

            variant = QuantVariant(
                dtype=dtype,
                label=label,
                repo_id=repo_id,
                source="gguf_file",
                gguf_file=first,
                file_bytes=entry["bytes"] if entry["measured"] else None,
                shard_count=shards,
                shard_files=tuple(sorted(entry["files"])),
                # Launchable since there is a llama.cpp runtime to launch it
                # on, and this is the ONE GGUF row that should be: it names a
                # specific file, so `resolver/gguf.py` has read its tensor
                # directory and `file_bytes` is measured rather than
                # estimated. The repository-level rows below stay refused for
                # the opposite reason -- a repository holding nine
                # quantizations does not say which one a launch would get, and
                # a launcher that globbed would pick the lexicographically first, which is a
                # choice nobody made.
                launchable=True,
                note="; ".join(notes),
                gguf_architecture=arch,
                gguf_base=base,
                gguf_projector=gguf_names.projector_beside(first, info.siblings),
            )
            out.append(variant)
            if add_to is not None:
                add_to(variant)
        return out


# ---- helpers -------------------------------------------------------------


def _shard_bytes(info: ModelInfo) -> int | None:
    return info.shard_bytes()


def _count_local_shards(path: Path) -> tuple[int | None, int | None]:
    """Exact parameters and bytes from the safetensors headers in a directory.

    Reading the headers is the whole point: a parameter count computed from
    layer and hidden size is a formula, and formulas are what this component
    exists to replace.
    """
    shards = [path / name for name in loaded_shards(p.name for p in path.glob("*.safetensors"))]
    if not shards:
        return None, None
    params = 0
    nbytes = 0
    for shard in shards:
        try:
            header = read_local_header(shard)
        except (OSError, MetadataUnavailable):
            return None, None
        shard_params, shard_bytes = count_safetensors_params(header)
        params += shard_params
        nbytes += shard_bytes
    return (params or None), (nbytes or None)


def _weight_byte_warnings(
    total_params: int, dtype: str, weight_bytes: int | None
) -> list[str]:
    if not weight_bytes or not total_params:
        return []
    expected = total_params * bytes_per_param(dtype)
    if expected <= 0:
        return []
    ratio = weight_bytes / expected
    if ratio > 1.03:
        return [
            f"weights occupy {weight_bytes / 1024**3:.1f} GiB on disk against the "
            f"{expected / 1024**3:.1f} GiB that {total_params / 1e9:.1f}B parameters at "
            f"{dtype} implies, because the repo is mixed precision; charge the "
            "measured figure, which the resolution carries as weight_bytes"
        ]
    return []


def _shape_from(model_id: str, mapped: Mapped, accounting, dtype: str) -> ModelShape:
    return ModelShape(
        model_id=model_id,
        num_layers=mapped.num_layers,
        hidden_size=mapped.hidden_size,
        num_attention_heads=mapped.num_attention_heads,
        num_kv_heads=mapped.num_kv_heads,
        vocab_size=mapped.vocab_size,
        total_params=accounting.total_params,
        dtype=dtype,
        head_dim=mapped.head_dim,
        num_experts=mapped.num_experts,
        num_experts_per_token=mapped.num_experts_per_token,
        active_params=accounting.active_params,
        sliding_window=mapped.sliding_window,
        layers_with_full_attention=mapped.layers_with_full_attention,
        cache_layout=mapped.cache_layout,
        num_loops=mapped.num_loops,
        min_chunk_tokens=mapped.min_chunk_tokens,
        position_table_bytes=mapped.position_table_bytes,
        intermediate_size=mapped.intermediate_size, moe_layers=len(mapped.moe_layer_indices),
        bidirectional_images=mapped.bidirectional_images,
        mla_latent_dim=mapped.mla_latent_dim,
        mla_rope_dim=mapped.qk_rope_head_dim,
        vision_params=accounting.vision_params,
        is_encoder_decoder=mapped.is_encoder_decoder,
        routed_expert_params=accounting.routed_expert_params,
        qwen4_cache=mapped.qwen4_cache,
    )


def _usable_model_type(value) -> str:
    """A config's `model_type` when it is a plausible one, else "": a
    stranger's file, whose text ends up in a refusal."""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z0-9_][a-z0-9_-]{0,63}", value) else ""


def _shared_gguf_architecture(variants: list[QuantVariant]) -> list[QuantVariant]:
    """Give every GGUF row the architecture the hub read off any one of them.

    Every row here is the same model (`quant_variants` keeps a hit only when
    `ModelResolver._quant_stem` reduces it to the asked model), and llama.cpp's
    converter names one ggml architecture per model, so one repository's
    reading speaks for the rest. The hub reads none for some (Mungert's
    Nemotron-3-Super repo, files in subfolders), and a row with none was
    offered on vLLM by format alone. Two disagreeing readings fill nothing.
    """
    seen = {v.gguf_architecture for v in variants if v.gguf_file and v.gguf_architecture}
    if len(seen) != 1:
        return variants
    arch = seen.pop()
    return [
        dataclasses.replace(v, gguf_architecture=arch)
        if v.gguf_file and not v.gguf_architecture else v
        for v in variants
    ]


def _per_layer_max(value) -> int:
    """A head count that may be one number or one per layer, as its largest."""
    if isinstance(value, (list, tuple)):
        return max((int(v) for v in value if v), default=0)
    return int(value or 0)


def _resolution_from_gguf(
    header: gguf_mod.GGUFHeader, name: str, dtype_override: str | None
) -> Resolution:
    """Build a shape from a GGUF header, measuring bytes tensor by tensor."""
    warnings: list[str] = []
    layers = int(header.get("block_count") or 0)
    hidden = int(header.get("embedding_length") or 0)
    heads = _per_layer_max(header.get("attention.head_count"))
    if not (layers and hidden and heads):
        raise UnsupportedArchitecture(
            f"GGUF header for {name!r} is missing block_count, embedding_length "
            "or attention.head_count"
        )

    kv_heads = header.get("attention.head_count_kv")
    if kv_heads is None:
        kv_heads = heads
        warnings.append(
            "GGUF header has no attention.head_count_kv; assuming multi-head "
            f"attention with {heads} KV heads (no grouping)"
        )
    # A hybrid (Nemotron-H, Jamba) lists heads per layer, 0 on its SSM layers.
    # The shape's single figure is the largest; the layout below prices each
    # layer by its own.
    kv_heads = _per_layer_max(kv_heads) or heads

    key_length = header.get("attention.key_length")
    head_dim = int(key_length) if key_length else (hidden // heads if heads else None)

    vocab = header.get("vocab_size")
    if not vocab:
        tokens = header.metadata.get("tokenizer.ggml.tokens")
        vocab = len(tokens) if tokens is not None else 0
    vocab = int(vocab or 0)
    if not vocab:
        vocab = 32000
        warnings.append("GGUF header declares no vocabulary size; assumed 32000")

    experts = int(header.get("expert_count") or 0)
    experts_used = int(header.get("expert_used_count") or 0)
    if experts and not experts_used:
        experts_used = 2
        warnings.append(
            f"GGUF header declares {experts} experts but no expert_used_count; "
            "assumed 2"
        )

    layout = cache_layout.from_gguf(header, num_layers=layers, head_dim=head_dim or 0)
    warnings.extend(layout.warnings)
    sliding_window = layout.sliding_window
    layers_full = layout.layers_with_full_attention

    total_params = header.total_params
    weight_bytes = header.total_bytes

    dtype = None
    quant_source = QuantSource.GGUF_FILE_TYPE
    if dtype_override:
        dtype = quant_detect.normalize_override(dtype_override)
        quant_source = QuantSource.OVERRIDE
    else:
        dtype = gguf_mod.dominant_file_type(header)
        if dtype is None:
            dtype = quant_detect.from_name(name)
            quant_source = QuantSource.REPO_NAME
        if dtype is None:
            dtype = gguf_mod.dominant_tensor_type(header)
            quant_source = QuantSource.GGUF_FILE_TYPE
        if dtype is None:
            dtype, source, extra = quant_detect.detect({}, name)
            quant_source = source
            warnings.extend(extra)

    measured_bpp = weight_bytes / total_params if total_params else 0.0
    if measured_bpp and abs(measured_bpp - bytes_per_param(dtype)) / measured_bpp > 0.03:
        warnings.append(
            f"the file averages {measured_bpp:.4f} bytes per parameter where {dtype} "
            f"implies {bytes_per_param(dtype):.4f}; GGUF mixes tensor types within a "
            "file, so charge the measured weight_bytes rather than the dtype"
        )

    active = None
    expert_params = header.expert_params()
    if experts and expert_params:
        fraction = experts_used / experts
        active = max(
            int(total_params - header.embedding_params() - expert_params * (1 - fraction)),
            int(total_params * 0.01),
        )

    shape = ModelShape(
        model_id=name,
        num_layers=layers,
        hidden_size=hidden,
        num_attention_heads=heads,
        num_kv_heads=kv_heads,
        vocab_size=vocab,
        total_params=total_params,
        dtype=dtype,
        head_dim=head_dim,
        num_experts=experts,
        num_experts_per_token=experts_used,
        active_params=active,
        sliding_window=sliding_window,
        layers_with_full_attention=layers_full,
        cache_layout=layout.groups,
        position_table_bytes=rotary.from_gguf(header, layout.groups),
        intermediate_size=_per_layer_max(header.get("feed_forward_length")),
        mla_latent_dim=None,
        vision_params=0,
    )

    architecture = header.architecture
    verdict = support.build_verdict((architecture,) if architecture else (), dtype, model_id=shape.model_id)
    if support.proved_by(shape.model_id) is None:
        warnings.append(
            "GGUF is llama.cpp's format. vLLM loads it only from an image carrying "
            "vllm-gguf-plugin (docker/vllm-gguf.Dockerfile), and only for an "
            "architecture the plugin maps; SGLang not at all"
        )

    return Resolution(
        shape=shape,
        revision="gguf",
        param_source=ParamSource.GGUF_TENSORS,
        quant_source=quant_source,
        support=verdict,
        warnings=warnings,
        weight_bytes=weight_bytes,
        # ggml names are lower case; a header that is not would skip the
        # file-vs-base check, which finds the ggml name by its case.
        architectures=(architecture.strip().lower(),) if architecture else (),
        model_type=architecture,
        max_position_embeddings=int(header.get("context_length") or 0) or None,
        param_breakdown={
            "total": total_params,
            "routed_experts": expert_params,
            "embedding": header.embedding_params(),
        },
        resolved_at=time.time(),
    )


def _dflash_block_size(architectures, config) -> int:
    """A DFlash head's ``block_size``, read only off a DFlash class.

    ``block_size`` is a common key with other meanings (paged attention, the
    vision tower), so the class name gates the read. RadixArk/Qwen4-35B-A3B-
    Dflash2 declares ``DFlash2DraftModel`` and ``block_size: 8``.
    """
    if not any("dflash" in str(a).lower() for a in architectures or ()):
        return 0
    try:
        block = int((config or {}).get("block_size") or 0)
    except (TypeError, ValueError):
        return 0
    return block if block > 1 else 0
