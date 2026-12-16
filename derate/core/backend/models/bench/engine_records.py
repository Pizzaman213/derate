"""What a running engine reported about itself: its decode rate and its KV cache.

Two records the fit gate reads back, written without anybody running a sweep:

* :class:`DecodeRecord` -- tokens a second of one request an engine ran alone,
  filed by the metrics hub (``gateway/metrics.py::_remember_decode``).
* :class:`KvRecord` -- what one sequence holds, from the line vLLM prints at
  startup (``bench/kv_scrape.py``).

Both follow ``measurements.py``'s rule: keyed by everything that changes the
number, and a mismatch MISSES rather than approximating.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field, fields, replace
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING

from backend.core.paths import data_dir

from .kv_scrape import believable
from .measurements import _UNSAFE

if TYPE_CHECKING:
    from backend.contracts import ModelShape
    from backend.models.fit.speed import SpeedSample

log = logging.getLogger(__name__)


def _filename(parts: tuple[str, ...]) -> str:
    """A name a person can read, and a digest of what it stands for: `org/x-y`
    and `org-x/y` read the same, and one's record overwrote the other's."""
    digest = hashlib.sha256("|".join(parts).encode()).hexdigest()[:8]
    return f'{_UNSAFE.sub("-", "__".join(parts)).strip("-")[:200]}-{digest}.json'


# ---------------------------------------------------------------------------
# Measured decode rate
#
# The fit gate estimates a decode rate from other models measured on the same
# GPU (`fit/speed.py`). These records are the measurements it learns from: the
# metrics hub files one from every request an engine ran alone
# (`gateway/metrics.py::_remember_decode`), so the estimate for a machine
# is fitted to what it did, and a model that has run is cited instead of estimated.

DECODE_SUBDIR = "measurements/decode"


def decode_records_dir() -> Path:
    return data_dir() / DECODE_SUBDIR


@dataclass(frozen=True)
class DecodeRecord:
    """A measured decode rate for one model on one machine under one runtime.

    Unlike `measurements.SpecRecord` this does not need a sweep, though
    `tests/decode_sweep.py` writes them too. It accumulates from **production
    traffic**: every real request already moves
    `vllm:generation_tokens_total` and `vllm:request_decode_time_seconds_sum`,
    so the engine has been reporting its own rate all along and nothing read
    it. That matters for accuracy -- a synthetic sweep measures the workload
    somebody chose, while this measures the one that actually ran.

    Keyed like SpecRecord and for the identical reason: decode is
    bandwidth-bound, so the same model on a different part is a different
    number, and a vLLM release can change the kernels underneath it. A mismatch
    on any key component MISSES rather than approximating.

    ``context_band`` is the one key component SpecRecord has no analogue for,
    and it is the one the 61.5-vs-120.5 gap was hiding in. Decode reads the
    cache for the tokens actually present, so the rate at 512 tokens of context
    and the rate at 8192 are different measurements of a correctly-working
    engine. Banding by power of two keeps that honest without making every
    request its own record.
    """

    model_id: str
    gpu_name: str
    memory_bandwidth_gbps: float
    runtime_version: str
    #: Rounded DOWN to a power of two. See the class docstring.
    context_band: int
    #: How many sequences the engine was decoding concurrently, banded the same
    #: way: per-sequence decode slows as the batch grows, so a rate measured at
    #: 16 is not the rate at 1.
    concurrency_band: int

    #: The measurement itself, and the evidence behind it.
    decode_tps: float
    tokens: float
    decode_seconds: float
    requests: float
    #: What `fit.predict_decode_tps` said for the same deployment, so the two
    #: travel together and the ratio is never recomputed from a stale input.
    predicted_tps: float | None
    measured_at: float
    notes: list[str] = field(default_factory=list)
    #: The cache length averaged over the measured steps, in tokens; the band
    #: above is this rounded. 0.0 on a record written before it existed.
    mean_context_tokens: float = 0.0
    #: The cache width the deployment ran; "" when nobody recorded it.
    kv_dtype: str = ""
    #: The split it ran under. A TP=2 rate is two ranks' bandwidth and a wire.
    world: str = "tp1-pp1-ep1"
    #: What one token read at that context, and the expert blocks it passed:
    #: what `fit/speed.py` needs to learn from this model about another. 0.0 is
    #: not recorded, and such a record teaches nothing beyond itself.
    bytes_per_token: float = 0.0
    moe_blocks: int = 0
    #: The weights' part of that. A repository serves several quantizations
    #: under one id, and a bf16 rate answered for all of them without it.
    weight_bytes: float = 0.0

    @property
    def ratio(self) -> float | None:
        """Measured over predicted. None when there was no prediction to check.

        Above 1.0 means the gate is pessimistic, which is the safe direction for
        a gate and the wrong direction for a number on a card that says how fast
        this will be.
        """
        if not self.predicted_tps:
            return None
        return self.decode_tps / self.predicted_tps

    def sample(self, *, exact: bool = False) -> SpeedSample:
        """This record as `fit/speed.py` reads one."""
        from backend.models.fit.speed import SpeedSample

        return SpeedSample(
            model_id=self.model_id,
            gpu_name=self.gpu_name,
            bandwidth_gbps=self.memory_bandwidth_gbps,
            bytes_per_token=self.bytes_per_token,
            moe_blocks=self.moe_blocks,
            decode_tps=self.decode_tps,
            exact=exact,
            context=self.context_band,
            weight_bytes=self.weight_bytes,
        )

    def key(self) -> str:
        return "|".join(
            (
                self.model_id,
                self.gpu_name,
                f"{self.memory_bandwidth_gbps:.0f}",
                self.runtime_version,
                str(self.context_band),
                str(self.concurrency_band),
                self.world,
                f"{self.weight_bytes:.0f}",
            )
        )

    def filename(self) -> str:
        parts = (
            self.model_id,
            self.gpu_name,
            self.runtime_version,
            f"ctx{self.context_band}",
            f"seq{self.concurrency_band}",
            self.world,
            f"w{self.weight_bytes / 1e6:.0f}",
        )
        return _filename(parts)


def read_per_token(shape: ModelShape, context: float, kv_dtype: str | None, runtime: str) -> dict:
    """A record's cost fields: what one token of *shape* read at *context*.

    Every writer of a `DecodeRecord` takes them from here. One that left them
    out was averaged into a full record as zero bytes, and the fit for that GPU
    learned from a model eleven times lighter than the one that ran.
    """
    from backend.models.fit.decode import weight_bytes_per_token
    from backend.models.fit.kv import effective_kv_dtype, kv_cache_bytes
    from backend.models.fit.speed import moe_blocks

    weights = weight_bytes_per_token(shape)
    return {
        "mean_context_tokens": context,
        "kv_dtype": kv_dtype or "",
        "weight_bytes": weights,
        "bytes_per_token": weights
        + kv_cache_bytes(shape, int(context), 1, effective_kv_dtype(kv_dtype, shape, runtime)),
        "moe_blocks": moe_blocks(shape),
    }


def save_decode(record: DecodeRecord, *, directory: Path | None = None) -> Path | None:
    """Write one decode record, adding it to the one already under its key.
    Best effort, same as :func:`save`.

    Added, not replaced: the key is the same model, hardware, runtime, bands
    and split, so each request recorded is the same measurement again, and the
    rate is re-derived from the summed tokens and seconds.
    """
    target = directory or decode_records_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        path = target / record.filename()
        prior = next((r for r in _read_decode([path]) if r.key() == record.key()), None)
        if prior is not None and prior.bytes_per_token and not record.bytes_per_token:
            return path  # it teaches less than what is there, and would average a zero in
        if prior is not None and prior.bytes_per_token:
            tokens = prior.tokens + record.tokens
            seconds = prior.decode_seconds + record.decode_seconds
            share = record.tokens / tokens if tokens else 1.0

            def mean(old: float, new: float) -> float:
                return old + (new - old) * share

            record = replace(
                record,
                tokens=tokens,
                decode_seconds=seconds,
                requests=prior.requests + record.requests,
                decode_tps=round(tokens / seconds, 2) if seconds else record.decode_tps,
                mean_context_tokens=mean(prior.mean_context_tokens, record.mean_context_tokens),
                bytes_per_token=mean(prior.bytes_per_token, record.bytes_per_token),
            )
        path.write_text(json.dumps(asdict(record), indent=2, sort_keys=True))
        return path
    except OSError:
        log.warning("could not write the decode measurement", exc_info=True)
        return None


def load_decode_all(*, directory: Path | None = None) -> list[DecodeRecord]:
    """Every readable decode record. A corrupt file is skipped, never raised."""
    target = directory or decode_records_dir()
    return _read_decode(sorted(target.glob("*.json"))) if target.is_dir() else []


def _numeric(record, *optional: str):
    """*record*, or TypeError when a number in it is not one: a null rate read
    back from a damaged file failed every plan on that GPU."""
    for f in fields(record):
        value = getattr(record, f.name)
        if f.type in ("int", "float") or (f.name in optional and value is not None):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                raise TypeError(f"{f.name} is {value!r}")
    return record


def _read_decode(paths: list[Path]) -> list[DecodeRecord]:
    out: list[DecodeRecord] = []
    for path in paths:
        if not path.exists():
            continue
        try:
            record = _numeric(DecodeRecord(**json.loads(path.read_text())), "predicted_tps")
            if record.bytes_per_token and not record.sample().believable:
                raise ValueError(f"{record.decode_tps} tok/s is not a rate its memory allows")
            out.append(record)
        except (OSError, ValueError, TypeError, OverflowError):
            log.warning("skipping unreadable decode measurement %s", path, exc_info=True)
    return out


def speed_samples(gpu_name: str, runtime: str, version: str | None, *, directory: Path | None = None) -> list:
    """This cluster's single-stream, single-rank decode rates on *gpu_name*, as
    `fit/speed.py` reads them, oldest first.

    Only vLLM reports the counters a record is made from, so any other engine
    has none. One taken under *version*, the build that would launch now
    (`launch_version`), is marked ``exact``: it answers for its own model. An
    older build's still says how fast the machine is.
    """
    if runtime != "vllm":
        return []
    return [
        r.sample(exact=bool(version) and r.runtime_version == version)
        for r in sorted(load_decode_all(directory=directory), key=lambda r: r.measured_at)
        if r.gpu_name == gpu_name and r.bytes_per_token > 0
        and r.concurrency_band == 1 and r.world == "tp1-pp1-ep1"
    ]


def matching_decode(
    model_id: str,
    *,
    gpu_name: str | None = None,
    memory_bandwidth_gbps: float | None = None,
    runtime_version: str | None = None,
    context_band: int | None = None,
    concurrency_band: int | None = None,
    directory: Path | None = None,
) -> list[DecodeRecord]:
    """Records for *model_id*, narrowed by whatever the caller can name.

    Every ``None`` criterion stops narrowing rather than excluding -- the same
    rule :func:`matching` follows. A caller that does not know the runtime
    version is asking a broader question, not an impossible one.

    Ordered best-match first: exact context band before near ones, because a
    rate measured at the context you are asking about is the answer and a rate
    measured at a different one is an estimate.
    """
    found = [r for r in load_decode_all(directory=directory) if r.model_id == model_id]
    if gpu_name is not None:
        found = [r for r in found if r.gpu_name == gpu_name]
    if memory_bandwidth_gbps is not None:
        found = [
            r
            for r in found
            if abs(r.memory_bandwidth_gbps - memory_bandwidth_gbps) < 1.0
        ]
    if runtime_version is not None:
        found = [r for r in found if r.runtime_version == runtime_version]
    if concurrency_band is not None:
        found = [r for r in found if r.concurrency_band == concurrency_band]
    if context_band is None:
        return sorted(found, key=lambda r: -r.measured_at)
    return sorted(
        found,
        key=lambda r: (abs((r.context_band or 1).bit_length() - context_band.bit_length()),
                       -r.measured_at),
    )


# ==========================================================================
# KV cache: what one sequence actually costs, by the engine's own count
# ==========================================================================

KV_SUBDIR = "measurements/kv"


def kv_records_dir() -> Path:
    return data_dir() / KV_SUBDIR


@dataclass(frozen=True)
class KvRecord:
    """The KV cache one sequence held on a real launch, per rank.

    Written when vLLM reports the pool derate handed it (``bench/kv_scrape.py``):
    ``pool_bytes`` over the concurrency the engine says that pool holds at
    ``context``. That counts every byte the engine keeps per sequence --
    hybrid state and its page padding included -- which the fit gate's
    arithmetic can only estimate, so a matching record replaces the estimate.

    **Keyed exactly, and a mismatch MISSES.** The model, the engine and its
    version (block sizes and hybrid page layout move between releases), the GPU
    (vLLM sizes the prefill chunk to the card, and a windowed layer reserves
    one), the KV dtype, the context, the split and the options below each change
    the figure. A record at another context is never charged as this one's: it
    bounds the estimate there, and raises it by the share the estimate fell
    short (`fit/kv.py::measured_seq_bytes`).
    """

    model_id: str
    runtime: str
    runtime_version: str
    kv_dtype: str
    context: int
    tensor_parallel: int
    pipeline_parallel: int
    #: The engine's figure for one sequence on one rank.
    measured_seq_bytes: int
    #: What derate's own arithmetic makes one sequence on one rank of the same
    #: launch, whatever the gate charged it.
    estimated_seq_bytes: int
    #: The evidence: what derate handed the engine and what it said back.
    pool_bytes: int
    tokens: int | None
    max_concurrency: float | None
    #: True when the figure came from vLLM refusing to start.
    refused: bool
    deployment_id: str
    measured_at: float
    #: What it ran on and what was asked of it (`kv_scrape.launch_key`): the
    #: cards, the prefill chunk the engine took there, prefix caching (a hybrid
    #: keeps spare states for it; "" is the engine's default) and whether the
    #: images were left out. A record from before the card was kept has none,
    #: and matches nothing.
    gpu_name: str = ""
    chunk_tokens: int = 0
    prefix_caching: str = ""
    text_only: bool = False

    @property
    def ratio(self) -> float | None:
        """Measured over estimated. Above 1.0 the gate under-charged."""
        if not self.estimated_seq_bytes:
            return None
        return self.measured_seq_bytes / self.estimated_seq_bytes

    def key(self) -> tuple:
        """Everything that must match but the context (`matching_kv`)."""
        return (
            self.model_id, self.runtime, self.runtime_version, self.kv_dtype,
            self.tensor_parallel, self.pipeline_parallel,
            self.gpu_name, self.chunk_tokens, self.prefix_caching, self.text_only,
        )

    def filename(self) -> str:
        parts = (
            self.model_id, self.runtime, self.runtime_version, self.kv_dtype,
            f"ctx{self.context}", f"tp{self.tensor_parallel}", f"pp{self.pipeline_parallel}",
            self.gpu_name, f"chunk{self.chunk_tokens}", f"prefix{self.prefix_caching or '-default'}",
            "text" if self.text_only else "all",
        )
        return _filename(parts)


def save_kv(record: KvRecord, *, directory: Path | None = None) -> Path | None:
    """Write one KV record; last writer wins within a key. Best effort."""
    target = directory or kv_records_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        path = target / record.filename()
        path.write_text(json.dumps(asdict(record), indent=2, sort_keys=True))
        return path
    except OSError:
        log.warning("could not write the KV measurement", exc_info=True)
        return None


def load_kv_all(*, directory: Path | None = None) -> list[KvRecord]:
    """Every readable KV record. A corrupt file is skipped, never raised."""
    target = directory or kv_records_dir()
    if not target.is_dir():
        return []
    out: list[KvRecord] = []
    for path in sorted(target.glob("*.json")):
        try:
            out.append(_numeric(KvRecord(**json.loads(path.read_text())), "tokens", "max_concurrency"))
        except (OSError, ValueError, TypeError, OverflowError):
            log.warning("skipping unreadable KV measurement %s", path, exc_info=True)
    return out


def matching_kv(
    model_id: str,
    *,
    runtime: str,
    runtime_version: str,
    kv_dtype: str,
    context: int,
    tensor_parallel: int,
    pipeline_parallel: int,
    gpu_name: str,
    chunk_tokens: int,
    prefix_caching: str = "",
    text_only: bool = False,
    directory: Path | None = None,
) -> KvRecord | None:
    """This launch's record at the context nearest the one asked about, or None.

    Every other key is exact: unlike decode, a KV figure is never offered from a
    neighbouring shape. A record at another context is not this launch's figure:
    the gate corrects its estimate by it (`fit/kv.py::measured_seq_bytes`).
    """
    want = (model_id, runtime, runtime_version, kv_dtype, int(tensor_parallel), int(pipeline_parallel),
            gpu_name, int(chunk_tokens), prefix_caching, text_only)
    found = [r for r in load_kv_all(directory=directory) if gpu_name and r.key() == want
             and believable(r.measured_seq_bytes, r.estimated_seq_bytes)]
    return min(found, key=lambda r: (abs(r.context - context), -r.measured_at)) if found else None
