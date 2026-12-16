"""Download a repository's weights into the hub cache, and nothing else.

Run by ``prefetch.Prefetcher`` as its own process group so pause is a signal:
``python -m backend.models.deploy.prefetch_worker --repo R [--revision V]
[--pattern P ...] --cache-dir D``. It calls the same ``snapshot_download``
the node's weights job calls at launch, into the same directory, so a later launch finds the
blobs complete and skips them, and a resumed prefetch picks up ``.incomplete``
files where the killed one stopped.

Exit 0 on success; on failure one ``derate-prefetch-error: <message>`` line on
stderr and exit 1, which is the only thing the parent reads.
"""

from __future__ import annotations

import argparse
import fnmatch
import sys

ERROR_PREFIX = "derate-prefetch-error: "

#: Folders holding the same weights again in a format no engine here opens:
#: OpenAI's and Meta's reference checkpoint, and OpenAI's Apple Metal build.
#: vLLM skips ``original/`` itself. Fetched, they made gpt-oss-120b a 182 GiB
#: download for 61 GiB of weights (2026-12-15).
DUPLICATE_WEIGHTS = ("original/*", "metal/*")


def skipped(patterns) -> list[str]:
    """The duplicate folders a download leaves out: all of them, but for one
    *patterns* itself asks for a file of."""
    return [d for d in DUPLICATE_WEIGHTS if not any(p.startswith(d[:-1]) for p in patterns or ())]


def wanted_bytes(sizes: dict[str, int], patterns) -> int:
    """Bytes a download of these files will fetch, by the rule `main` gives
    ``snapshot_download``, so a progress total and the transfer agree."""
    skip = skipped(patterns)
    return sum(
        size for name, size in sizes.items()
        if (not patterns or any(fnmatch.fnmatch(name, p) for p in patterns))
        and not any(fnmatch.fnmatch(name, p) for p in skip)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prefetch_worker")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--revision", default=None)
    parser.add_argument("--pattern", action="append", default=[])
    parser.add_argument("--cache-dir", required=True)
    args = parser.parse_args(argv)
    try:
        from huggingface_hub import snapshot_download

        snapshot_download(
            repo_id=args.repo,
            revision=args.revision,
            allow_patterns=args.pattern or None,
            ignore_patterns=skipped(args.pattern),
            cache_dir=args.cache_dir,
        )
    except Exception as exc:  # noqa: BLE001 -- the message is the product
        text = " ".join(str(exc).split()) or type(exc).__name__
        print(ERROR_PREFIX + text, file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
