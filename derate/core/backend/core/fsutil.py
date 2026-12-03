"""Restricting a file to this account, on a filesystem that may not do modes.

Ten call sites write a secret and then ask for mode 0600: the cluster token,
enrollment tokens, the shell key, provider API keys, the settings file and the
roster. Two things about that are not portable, and they fail in opposite ways.

``os.fchmod`` **does not exist on Windows**. It is called before any content is
written and inside a ``try`` whose handler re-raises, so on Windows the API-key
store does not degrade -- it raises ``AttributeError`` and the write is lost.
That is a crash, not a hardening gap.

``os.chmod`` *does* exist on Windows and does almost nothing: it toggles the
read-only attribute and restricts nobody. Left alone it is worse than the
crash, because the file is written, the call returns, and every reader of this
code believes the mode took.

So: harden where we can, say so where we cannot, and never let either one be
silent. :func:`confidentiality` is what the product reports on screen, because
a key that other local users can read is a fact the operator has to be told
rather than something to leave in a comment.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

#: Paths already warned about. A node rewrites its settings and secrets on a
#: timer, and one honest warning is information where fifty an hour is noise.
_warned: set[str] = set()

#: Whether this platform can express "this file is mine alone" as a mode.
#: A capability test, not a platform name: it is true of Linux and macOS, false
#: of Windows, and it stays correct on whatever asks the question next.
MODES_ARE_ENFORCED = hasattr(os, "fchmod")


@dataclass(frozen=True)
class Confidentiality:
    """Whether files this process writes can be restricted to this account."""

    enforced: bool
    mechanism: str
    note: str


def confidentiality() -> Confidentiality:
    if MODES_ARE_ENFORCED:
        return Confidentiality(
            enforced=True,
            mechanism="posix-mode-0600",
            note="Secrets are written readable and writable only by this user.",
        )
    return Confidentiality(
        enforced=False,
        mechanism="none",
        note=(
            "This machine cannot restrict a file to your account by mode, so "
            "anyone who can log in here can read the stored provider keys and "
            "the cluster token. Supply keys through environment variables and "
            "store only the reference, or restrict the data directory yourself."
        ),
    )


def _warn_once(path: Path | str) -> None:
    key = str(path)
    if key in _warned:
        return
    _warned.add(key)
    log.warning(
        "%s could not be restricted to this account: this platform does not "
        "enforce file modes. Any user who can log in to this machine can read "
        "it. Prefer an environment variable for provider keys.",
        key,
    )


def harden_fd(fd: int, path: Path | str) -> bool:
    """Restrict an open file to this user. True when the mode was applied.

    *path* is for the message only; the mode goes on the descriptor, before any
    content is written, which is the property the existing call sites already
    rely on and the reason this takes an fd rather than a name.
    """
    if not MODES_ARE_ENFORCED:
        _warn_once(path)
        return False
    try:
        os.fchmod(fd, 0o600)
        return True
    except OSError as exc:
        # A filesystem that accepts the open but not the mode -- some network
        # and FAT mounts. Same honest outcome as a platform that has no modes.
        log.warning("could not set mode 0600 on %s: %s", path, exc)
        return False


def harden_path(path: Path | str) -> bool:
    """Same, for a file already in place. True when the mode was applied."""
    if not MODES_ARE_ENFORCED:
        _warn_once(path)
        return False
    try:
        os.chmod(path, 0o600)
        return True
    except OSError as exc:
        log.warning("could not set mode 0600 on %s: %s", path, exc)
        return False


def private_sqlite(path: Path | str) -> bool:
    """Make a SQLite database (and its WAL and shared-memory files) 0600.

    Called before ``sqlite3.connect``. A new database is created here at 0600
    rather than left to SQLite, which would create it at 0644 under the usual
    umask -- and SQLite gives ``-wal`` and ``-shm`` the main file's mode, so
    getting the main file right at birth is what keeps those private too. A
    database already on disk at 0644, from a build before this existed, is
    chmodded, with whichever of its companions exist. Creates the parent
    directory. True when the main file's mode was applied.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if MODES_ARE_ENFORCED:
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    applied = harden_path(path)
    if MODES_ARE_ENFORCED:
        for suffix in ("-wal", "-shm"):
            companion = path.with_name(path.name + suffix)
            if companion.exists():
                harden_path(companion)
    return applied


def write_private_atomic(path: Path | str, text: str | bytes) -> None:
    """Write *text* (or bytes) to *path* as one rename, restricted to this user.

    A temporary file in the same folder, hardened before a byte is written,
    flushed to disk, then ``os.replace``: a reader sees the old file or the new
    one, never half of either, and a power cut leaves one of the two rather
    than an empty file under the real name (a rename can reach the disk before
    the data it points at unless the data is synced first). The folder is
    created if missing, and synced after the rename where the platform allows.
    """
    import tempfile

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}-")
    try:
        harden_fd(fd, path)
        data = text if isinstance(text, bytes) else text.encode("utf-8")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _sync_dir(path.parent)


def _sync_dir(folder: Path) -> None:
    """Make a rename in *folder* durable. Best effort: Windows cannot open a
    directory, and some filesystems refuse to fsync one."""
    try:
        dfd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)
