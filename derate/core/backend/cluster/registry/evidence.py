"""What a downloaded repository's own files say the model is.

Facts rather than a verdict, so the rule that turns them into a kind
(``models/resolver/kind.py``) can change without every node being updated.

Strangers wrote every file opened here, and this runs for each repository each
time somebody asks what is on the disk. So a read is small, opens nothing but
an ordinary file, and can only ever cost the repository it came from.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from itertools import islice
from pathlib import Path
from typing import BinaryIO

from backend.models.resolver import gguf_names
from backend.models.resolver.config_map import vision_config
from backend.models.resolver.gguf import read_opening

log = logging.getLogger(__name__)

#: The most of any one metadata file that is read. A config is a few KiB, and
#: a card's front matter sits at its top.
_METADATA_BYTES = 1 << 20

#: The most files looked at in one repository.
_MAX_FILES = 4000

_WEIGHTS = (".safetensors", ".gguf", ".bin", ".pt", ".pth", ".ckpt", ".nemo", ".onnx")
#: One part of a split set. Looser than ``gguf_names``' rule, which is the five
#: digits llama.cpp writes: DeepSeek-V3 is ``-00001-of-000163`` and Kimi-K2 is
#: ``-1-of-61``, and a part nobody recognised read as a whole model.
_PART = re.compile(r"-(\d{1,9})-of-(\d{1,9})(?=\.\w+$)")
#: A sentence-transformers module beside the model ("2_Dense/model.safetensors").
_MODULE = re.compile(r"^\d+_[^/]*/")
#: Bigger than any tokenizer, so whatever it is, it is most likely the model.
_SURELY_A_MODEL = 64 << 20

#: The most revisions asked whether the weights are in them.
_MAX_REVISIONS = 8

_CARD_TAG = re.compile(r"^pipeline_tag:[ \t]*[\"']?([\w-]{1,64})", re.M)


def read(repo: Path, revisions: list[str]) -> dict | None:
    """The evidence in one cached repository, or None when there is none to
    read. Never raises: an exception here would hide every other repository on
    the node along with this one."""
    try:
        return _read(repo, revisions)
    except Exception:  # whatever the file managed, it is this file's problem
        log.warning("could not read what %s says it is", repo.name, exc_info=True)
        return None


def _open(path: Path) -> BinaryIO:
    """An ordinary file, or OSError. Opening a named pipe waits for a writer and
    opening a device can do anything, and every container that mounts the cache
    can leave one in it. Asked again once open, in case it was swapped."""
    if not stat.S_ISREG(path.stat().st_mode):
        raise OSError(f"{path} is not an ordinary file")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{path} is not an ordinary file")
    return os.fdopen(fd, "rb")


def _text(path: Path) -> str:
    try:
        with _open(path) as handle:
            return handle.read(_METADATA_BYTES).decode("utf-8", "replace")
    except OSError:
        return ""


def _config(snapshot: Path) -> dict:
    try:
        loaded = json.loads(_text(snapshot / "config.json"))
    except (ValueError, RecursionError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _gguf_opening(path: Path) -> dict:
    try:
        with _open(path) as handle:
            return read_opening(handle)
    except OSError:
        return {}


def _card_tag(snapshot: Path) -> str | None:
    """The tag in the card's YAML front matter. The same words further down are
    prose, not the publisher's answer."""
    card = _text(snapshot / "README.md")
    if not card.startswith("---"):
        return None
    found = _CARD_TAG.search(card[3:].split("\n---", 1)[0])
    return found.group(1) if found else None


def _files(snapshot: Path) -> list[str]:
    """Every file in the revision, as a path inside it, in order."""
    walk = (
        os.path.relpath(os.path.join(folder, name), snapshot)
        for folder, _, names in os.walk(snapshot)
        for name in names
    )
    return sorted(islice(walk, _MAX_FILES))


def _whole_weights(snapshot: Path, names: list[str]) -> bool | None:
    """Whether one complete set of weights is here. None when something as big
    as a model is, in a format this cannot judge.

    Resolving a model caches its config and nothing else, and that folder looks
    like a download to anything counting folders. A split set counts when every
    part is there, so one still arriving does not.
    """
    unknown = False
    parts: dict[tuple[str, str, int], int] = {}
    for name in names:
        low = name.lower()
        try:
            size = (snapshot / name).stat().st_size
        except OSError:  # a link to a blob that never finished
            continue
        if not low.endswith(_WEIGHTS):
            unknown = unknown or size >= _SURELY_A_MODEL
            continue
        if not size or _MODULE.match(name):
            continue
        if low.endswith(".gguf") and not gguf_names.is_weight_file(name):
            continue
        # Trainers leave small pickles with the same endings (optimizer.pt).
        if size < (1 << 20) and not low.endswith((".safetensors", ".gguf")):
            continue
        part = _PART.search(name)
        if part is None:
            return True
        # The ending too, or half of each of two formats makes one whole model.
        key = (name[: part.start()], low[part.end() :], int(part.group(2)))
        parts[key] = parts.get(key, 0) + 1
        if parts[key] >= key[2]:
            return True
    return None if unknown else False


def _weights(repo: Path, revisions: list[str]) -> bool | None:
    """Over every revision: a publisher's new commit moves ``main`` to one that
    holds a config, and the weights are still on the disk under the last."""
    found: bool | None = False
    for revision in revisions[:_MAX_REVISIONS]:
        snapshot = repo / "snapshots" / revision
        here = _whole_weights(snapshot, _files(snapshot))
        if here:
            return True
        found = None if here is None else found
    return found


def _read(repo: Path, revisions: list[str]) -> dict | None:
    if not revisions:
        return None
    main = _text(repo / "refs" / "main").strip()
    if main not in revisions:
        main = revisions[-1]
    snapshot = repo / "snapshots" / main
    names = _files(snapshot)

    config = _config(snapshot)
    architectures = config.get("architectures")
    # sentence-transformers' own file, or a GGUF's pooling key below.
    pools = "modules.json" in names

    ggufs = [n for n in names if n.lower().endswith(".gguf")]
    weights = next((n for n in ggufs if gguf_names.is_weight_file(n)), None)
    if not architectures and weights is not None:
        opening = _gguf_opening(snapshot / weights)
        name = opening.get("general.architecture")
        if isinstance(name, str):
            architectures = [name]
            pools = pools or bool(opening.get(f"{name}.pooling_type"))

    return {
        "architectures": (
            # JSON can spell half a surrogate pair, which no response can send.
            [str(a)[:120].encode("utf-8", "replace").decode() for a in architectures[:8]]
            if isinstance(architectures, list)
            else []
        ),
        "pipeline_tag": _card_tag(snapshot),
        "pools": pools,
        "vision": vision_config(config) is not None or any(map(gguf_names.is_mmproj, ggufs)),
        "weights": _weights(repo, [main, *(r for r in revisions if r != main)]),
    }
