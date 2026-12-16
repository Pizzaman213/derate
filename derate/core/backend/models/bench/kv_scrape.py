"""vLLM's own account of the KV cache it built, read off its startup log.

derate hands vLLM the cache it priced (``--kv-cache-memory-bytes``, see
``deploy/manager.py::_launch_kv_cache_bytes``), so the engine never sizes its
own. What it does do is say what that pool holds, in two lines this module
reads:

    GPU KV cache size: 6,304 tokens, Maximum concurrency for 2,048 tokens per request: 3.08x

    ValueError: To serve at least one request with the model's max seq len
    (8192), 1.37 GiB KV cache is needed, which is larger than the available KV
    cache memory (1.17 GiB)

The first is a measurement of what one sequence costs at that context: the
pool divided by the concurrency vLLM says it holds. It counts everything the
engine keeps per sequence -- attention pages, Mamba and DeltaNet state, the
padding hybrid pages carry -- so it is the figure ``fit/kv.py``'s arithmetic
is checked against. The second is the same fact from a launch that did not
start: the bytes one sequence needs, stated by the engine itself.

The log is matched by regular expression against the sentence and
not the logger's prefix, for the reason ``metrics_scrape.py`` gives: the
prefix (``(EngineCore pid=107) INFO 12-04 ... [kv_cache_utils.py:2312]``)
changes between releases, the sentence has not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

GIB = 2**30

#: Bounded: a log also carries text the model's repository chose, and a
#: 400-digit number in it is no reading.
_COUNT, _SIZED = r"([\d,]{1,18})", r"(\d{1,9}(?:\.\d{1,9})?)"
_SIZE = re.compile(
    rf"GPU KV cache size:\s*{_COUNT}\s*tokens,\s*Maximum concurrency for\s*"
    rf"{_COUNT}\s*tokens per request:\s*{_SIZED}x"
)
_NEEDED = re.compile(
    rf"max seq len \({_COUNT}\),\s*{_SIZED}\s*GiB KV cache is needed, which is "
    rf"larger than the available KV cache memory \({_SIZED}\s*GiB\)"
)
#: The least and the most of the gate's own arithmetic a reading may come to. The
#: arithmetic is off by tens of percent where it is off, and by six times at the
#: most (Whisper, whose cross-attention it leaves out); a line that says a
#: sequence costs a thousandth of it was not written by the engine's allocator.
#: Never compared with an earlier record: each launch then undercut the last,
#: and six of them walked 2.5 GiB down to nothing.
LEAST_SHARE, MOST_SHARE = 0.45, 8.0


def _num(text: str) -> int:
    return int(text.replace(",", ""))


@dataclass(frozen=True)
class KvReading:
    """One line's worth: either the pool vLLM built, or the one it refused."""

    #: The context the engine measured against (its max_model_len).
    context: int
    #: Tokens the pool holds and sequences of `context` it says that is, from
    #: a launch that started. None on a refusal.
    tokens: int | None = None
    max_concurrency: float | None = None
    #: From a refusal: what one sequence needs and what it was given, in bytes
    #: (vLLM prints GiB to two places, so these are good to about 5 MiB).
    needed_bytes: int | None = None

    @property
    def refused(self) -> bool:
        return self.needed_bytes is not None


def read_line(line: str) -> KvReading | None:
    """The KV fact in one log line, or None when the line holds none."""
    if "KV cache" not in line:
        return None
    found = _SIZE.search(line)
    if found:
        concurrency = float(found.group(3))
        if concurrency <= 0:
            return None
        return KvReading(
            context=_num(found.group(2)),
            tokens=_num(found.group(1)),
            max_concurrency=concurrency,
        )
    found = _NEEDED.search(line)
    if found:
        return KvReading(
            context=_num(found.group(1)),
            needed_bytes=int(float(found.group(2)) * GIB),
        )
    return None


def bytes_per_sequence(reading: KvReading, pool_bytes: int) -> int | None:
    """What one sequence at ``reading.context`` costs, by the engine's count.

    From a started launch, the pool derate handed over divided by the
    concurrency vLLM reported for it. From a refusal, the engine's own "is
    needed" figure. None when neither can be read.
    """
    if reading.needed_bytes is not None:
        return reading.needed_bytes
    if reading.max_concurrency and pool_bytes > 0:
        return int(pool_bytes / reading.max_concurrency)
    return None


def believable(measured: float, estimated: float) -> bool:
    """Whether the engine can have meant *measured* for a sequence derate's own
    arithmetic puts at *estimated*."""
    return estimated > 0 and LEAST_SHARE <= measured / estimated <= MOST_SHARE


def kv_key(kv_dtype: str | None) -> str | None:
    """The KV dtype a record is keyed on: what the launcher hands vLLM as
    `--kv-cache-dtype`, "auto" when it passes none. None when this build
    cannot render it. One function for both ends, because the plan carries the
    gateway's default ("fp16") where the stored deployment carries None, and
    both launch with no flag: keyed on the request, the first measurement
    never matched the plan that followed it."""
    try:
        from backend.models.Drate_infrince.flags import render_kv_cache_dtype

        return render_kv_cache_dtype(kv_dtype) or "auto"
    except ValueError:
        return None


def launch_key(options, runtime: str, profiles) -> dict:
    """What a `KvRecord` is keyed by beyond the model and its split, for both
    ends: the cards of *profiles* and the options that change the figure.

    The prefill chunk is the one the engine takes on those cards, not the one
    asked for. Keyed on a 0 for "its default", a GB10's 2,048-token figure was
    charged on an H100, which reads 8,192 and keeps 4.5 GiB more.
    """
    from backend.models.fit.engine_room import shared_chunk

    stated = getattr(options, "max_num_batched_tokens", None)
    caching = getattr(options, "prefix_caching", None)
    # A host tier changes what the engine keeps beside the cache: LFM3's pool
    # held 2.30 sequences without one and 2.24 with (2026-12-15).
    tier = "+host" if getattr(options, "kv_offload_gb", None) else ""
    return {
        "gpu_name": "+".join(sorted({p.gpu_name for p in profiles})),
        "chunk_tokens": shared_chunk(profiles, runtime, stated),
        "prefix_caching": ("" if caching is None else "on" if caching else "off") + tier,
        "text_only": bool(getattr(options, "language_model_only", False)),
    }


def engine_version(runtime: str, image: str | None = None) -> str | None:
    """The engine version the coordinator's image probe read, or None.

    Both ends of a KV record ask this same question -- the launch that writes
    one and the plan that looks one up -- so a record taken on one build is
    never offered for another. None means unknown, and an unknown version
    neither writes nor matches a record. So does a launch on *image* when that
    is not the one probed: a worker of another GPU generation, or an image the
    operator chose, runs a version nobody read.
    """
    try:
        from backend.models.resolver import support

        probed = support.probed(runtime)
        if probed and image and image != probed.image:
            return None
        version = getattr(probed, "version", None) if probed else None
    except Exception:
        return None
    return str(version) if version else None


def launch_version(adapter, runtime: str, node_ids) -> str | None:
    """The engine version a launch on *node_ids* would run, or None when the
    image its head node picks is not one derate has read. What that launch
    files its records under, so what every reader of them must ask for."""
    image_for = getattr(adapter, "image_for", None)
    return engine_version(runtime, image_for(runtime, list(node_ids)) if callable(image_for) else None)
