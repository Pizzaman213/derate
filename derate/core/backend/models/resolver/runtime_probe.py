"""Ask each runtime image what it can load -- at startup, and again later.

The startup probe runs once, and `imageprobe.image_id` never pulls, so on a
fresh node -- where the first launch is what pulls the image -- the hand-kept
table in `support.py` answered for the life of the process. `maybe_reprobe` is
called from the paths that read a support verdict: it costs a lock and a dict
scan when there is nothing to do, and starts at most one background probe per
`REPROBE_AFTER_S` for the runtimes whose image could not be read.

A runtime whose image WAS present and still could not be read is not retried
for the same image id: that is a container start each time, for the same
answer. A new image under the tag is a new question and is asked.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from . import imageprobe, support

log = logging.getLogger(__name__)

#: How long after a probe that could not read an image before asking again.
#: An image that arrives with the first launch on a fresh node is believed
#: within this long.
REPROBE_AFTER_S = 600.0


class RuntimeProbe:
    """One per resolver. Thread safe; every probe runs on a daemon thread."""

    def __init__(self, images: dict[str, str], cache_dir: Path) -> None:
        # {runtime: container image}. Empty means the static tables answer,
        # which is the state on any machine without docker.
        self.images = dict(images)
        self.cache_dir = cache_dir
        self._lock = threading.Lock()
        self.running = False
        self.started_at: float | None = None
        #: The image id each runtime's last attempt found -- None when the
        #: image was not on this machine, which is the case worth re-asking.
        self._seen: dict[str, str | None] = {}

    def start(self) -> None:
        """Probe every image on a thread of its own. Returns immediately."""
        if self.images:
            self._launch(dict(self.images))

    def maybe_reprobe(self) -> None:
        if not self.images:
            return
        with self._lock:
            if self.running or self.started_at is None:
                return  # never started, or one is in flight
            if time.monotonic() - self.started_at < REPROBE_AFTER_S:
                return
            pending = {
                runtime: image
                for runtime, image in self.images.items()
                if support.probed(runtime) is None
            }
        if pending:
            self._launch(pending)

    def idle(self) -> bool:
        with self._lock:
            return not self.running

    def _launch(self, images: dict[str, str]) -> None:
        with self._lock:
            if self.running:
                return
            self.running = True
            self.started_at = time.monotonic()
        threading.Thread(
            target=self._run, args=(images,), name="derate-imageprobe", daemon=True
        ).start()

    def _run(self, images: dict[str, str]) -> None:
        try:
            for runtime, image in images.items():
                self._probe_one(runtime, image)
        finally:
            with self._lock:
                self.running = False

    def _probe_one(self, runtime: str, image: str) -> None:
        try:
            ident = imageprobe.image_id(image)
        except Exception:  # pragma: no cover - probe is best effort
            ident = None
        if ident is not None and runtime in self._seen and self._seen[runtime] == ident:
            return  # this exact image already failed to answer
        self._seen[runtime] = ident
        found = None
        if ident is not None:
            try:
                found = imageprobe.probe(runtime, image, cache_dir=self.cache_dir)
            except Exception:  # pragma: no cover - probe is best effort
                found = None
        if found is None:
            log.info(
                "runtime probe: %s (%s) not readable here, keeping the static "
                "architecture table; asking again in %.0f min",
                runtime, image, REPROBE_AFTER_S / 60.0,
            )
            return
        support.record_probe(found)
        log.info(
            "runtime probe: %s loads %d architectures, per %s",
            runtime, len(found.architectures), found.provenance,
        )
