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
import functools
import shutil
import sys
from pathlib import Path

from backend.core.humanize import binary_bytes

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


def no_room(download, repo: str, cache_dir: str) -> str | None:
    """Why this machine's disk cannot take what *download* would still fetch.

    Asked before the first byte: a 341 GiB model that runs out at 300 leaves
    the machine with a full disk and nothing to serve. ``None`` also when the
    hub cannot be asked, since a download that is already complete needs no
    hub and no room.
    """
    try:
        files = [f for f in download(dry_run=True) if f.will_download]
    except Exception:  # noqa: BLE001 -- the download itself says what is wrong
        return None
    from huggingface_hub import get_hf_file_metadata, hf_hub_url
    from huggingface_hub.file_download import repo_folder_name

    cache = Path(cache_dir)
    blobs = cache / repo_folder_name(repo_id=repo, repo_type="model") / "blobs"
    wanted = sum(f.file_size for f in files)
    # What an interrupted download of these files left is picked up, not fetched
    # again. One of another file in the repository frees nothing, and only the
    # hub says which blob is whose.
    # `<etag>.incomplete` only: hubs that add an id to the name never resume one.
    if partial := {p.name.removesuffix(".incomplete"): p for p in blobs.glob("*.incomplete")}:
        for f in files:
            try:
                etag = get_hf_file_metadata(hf_hub_url(repo, f.filename, revision=f.commit_hash)).etag
                wanted -= partial[etag].stat().st_blocks * 512 if etag in partial else 0
            except Exception:  # noqa: BLE001 -- no credit for what cannot be read, or has just been renamed
                continue
    there = next(p for p in (cache, *cache.parents) if p.exists())
    free = shutil.disk_usage(there).free
    if wanted <= free:
        return None
    return (f"{binary_bytes(wanted)} still to fetch and {binary_bytes(free)} free on the disk holding {cache}. "
            f"Free {binary_bytes(wanted - free)} there, or choose a smaller model.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prefetch_worker")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--revision", default=None)
    parser.add_argument("--pattern", action="append", default=[])
    parser.add_argument("--cache-dir", required=True)
    args = parser.parse_args(argv)
    try:
        from huggingface_hub import snapshot_download

        download = functools.partial(
            snapshot_download,
            repo_id=args.repo,
            revision=args.revision,
            allow_patterns=args.pattern or None,
            ignore_patterns=skipped(args.pattern),
            cache_dir=args.cache_dir,
        )
        if why := no_room(download, args.repo, args.cache_dir):
            raise OSError(why)
        download()
    except Exception as exc:  # noqa: BLE001 -- the message is the product
        text = " ".join(str(exc).split()) or type(exc).__name__
        print(ERROR_PREFIX + text, file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
