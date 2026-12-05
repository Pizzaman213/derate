"""What kind of machine a node is, in the terms a release row is written in.

A container image is built for an OS, a CPU architecture, an accelerator and
-- for CUDA -- a range of compute capabilities. `derive` reads those four off a
`NodeProfile` and answers either a `Platform` or one sentence saying why it
could not, and that sentence is the refusal a launch on that node gets:
nothing here guesses an image for a machine it cannot describe, because the
guess that used to be made ("an agent that reports no arch keeps today's
image") picked an arm64-only build for whatever joined.

`platform_refusal` is the one predicate the plan path, the launcher and the
harness ask: derive, then let `images.image_source` look for a pinned or
catalogued image for that platform. It replaced `flags.arch_refusal`, which
knew one architecture per engine and nothing about compute capability.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from backend.contracts import DeviceClass, NodeProfile

#: Apple Silicon needs a native executor; derate's docker executor cannot reach
#: the GPU there. The issue holds the design; `derive` names it so an APPLE
#: node's refusal points at the work rather than at the node.
APPLE_ISSUE = "https://github.com/Pizzaman213/derate/issues/75"

#: The `cc` component of a platform key for an accelerator that has none.
NO_CC = "-"


@dataclass(frozen=True)
class Platform:
    """One machine class a release row can name.

    ``arch`` is None when it is not known -- the loose platform
    `images.image_for` builds from an architecture string alone -- and a row's
    ``arch`` of None means "multi-arch, runs anywhere"; `catalog.ReleaseRow.
    matches` treats an unknown on either side as a wildcard, so the one rule
    answers both "which image for this exact node" and "which image for an
    arm64 machine, whatever its card".
    """

    arch: str | None
    accel: str
    cc: float | None
    os: str = "linux"

    @property
    def key(self) -> str:
        """``linux/arm64/cuda/12.1``; ``linux/arm64/cpu/-`` with no CUDA.
        What a `Pin.platforms` entry holds and what the API prints."""
        cc = NO_CC if self.cc is None else format_cc(self.cc)
        return f"{self.os}/{self.arch or '?'}/{self.accel}/{cc}"

    def covers_key(self, key: str) -> bool:
        """Whether a `Pin.platforms` key describes this platform. An unknown
        component here (``arch`` None, ``accel`` empty, ``cc`` None) matches
        any -- the same wildcard rule as `catalog.ReleaseRow.matches`."""
        parts = key.split("/")
        if len(parts) != 4 or parts[0] != self.os:
            return False
        if self.accel and parts[2] != self.accel:
            return False
        if self.arch is not None and parts[1] != self.arch:
            return False
        if self.cc is not None and parts[3] != format_cc(self.cc):
            return False
        return True

    @classmethod
    def loose(cls, arch: str = "") -> "Platform":
        """The platform an architecture string alone describes: accelerator
        and compute capability unknown, so they match any row. ``accel`` is
        ``""`` here and `ReleaseRow.matches` reads that as a wildcard."""
        return cls(arch=arch or None, accel="", cc=None)


def format_cc(cc: float) -> str:
    """``12.1`` the way nvidia-smi and the profile spell it, never ``12.10``."""
    return f"{cc:.1f}"


def derive(profile: NodeProfile) -> Platform | str:
    """The platform *profile* describes, or the sentence saying why it cannot
    be placed on at all. A string is a refusal, verbatim, for the screen."""
    node = profile.node_id
    if not profile.arch:
        return f"{node} runs an agent that does not report its architecture; update it"
    cls = profile.device_class
    if cls in (DeviceClass.GB10, DeviceClass.DISCRETE):
        try:
            cc = float(profile.compute_capability)
        except (TypeError, ValueError):
            return (
                f"{node} reports no compute_capability for its GPU, and a CUDA image is "
                f"built for a range of them; update its agent, or check nvidia-smi there"
            )
        return Platform(arch=profile.arch, accel="cuda", cc=cc)
    if cls is DeviceClass.CPU:
        return Platform(arch=profile.arch, accel="cpu", cc=None)
    if cls is DeviceClass.APPLE:
        return (
            f"{node} is Apple Silicon, which needs a native executor; derate's docker "
            f"executor cannot reach the GPU there. {APPLE_ISSUE}"
        )
    return f"{node} could not be identified (no nvidia-smi); see registry/probe.py"


def platform_refusal(
    engine: str,
    profile: NodeProfile,
    *,
    pins=None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Why *engine* cannot run on *profile*'s machine for want of an image, or
    None when a pinned, catalogued or env-named image covers it.

    Asked after `flags.placement_refusal` (memory is the first question) and
    before anything is pulled. ``pins`` is the `EnginePinStore`; None asks
    the catalog alone, which is what the plan path has when no store is
    wired.
    """
    # images -> platform is the module-level direction (`image_for` builds a
    # loose Platform); this one call goes the other way, so it is deferred.
    from . import images
    from .engines import ENGINES

    spec = ENGINES.get(engine)
    if spec is None:
        return None
    platform = derive(profile)
    if isinstance(platform, str):
        return platform
    if images.image_source(spec, platform, pins=pins, env=env) is not None:
        return None
    # Names the relative path, not data_dir(): the harness pins this sentence
    # in EXPECTED.json and a machine's data directory must not leak into it.
    return (
        f"{engine} has no image for {profile.node_id} ({platform.key}): no row of its "
        f"release catalog covers that platform and nothing is pinned for it. Add a row to "
        f"engines/{engine}/releases.json in derate's data directory, or pick a runtime "
        f"that has one."
    )
