"""Which container image an engine runs on a machine.

One rule, in one function, so the launcher, the pin job, the plan path's
refusal, the node's own image probe and the capacity screen cannot
disagree: `image_source` answers for an exact platform, and `image_for` is
the same rule asked with an architecture string alone (or nothing), for the
callers that have no profile.

Precedence, and why in that order:

1. ``DERATE_<ENGINE>_IMAGE`` in the environment. A developer's override, so it
   bypasses the release catalog AND the pin -- which is what an override is
   for and why `envspec.py` says so beside each variable.
2. The engine's current pin, when the pin was verified on this platform. A
   pin names one row, so it covers the platforms that row is built for; a
   node of another platform is not served a pin that was never pulled or
   checked there.
3. The first catalog row matching the platform. An engine nobody has pinned
   keeps working on day one.
4. The engine's own `default_image`, only when the platform could not be
   derived at all (no profile). A derived platform no row covers is None,
   which `platform.platform_refusal` turns into the sentence on screen.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from . import catalog
from .engines import EngineSpec
from .platform import Platform

#: Where an image came from; the API shows it beside the reference.
SOURCES = ("env", "pin", "catalog", "default")


@dataclass(frozen=True)
class ImageChoice:
    image: str
    source: str
    #: The catalog row (or the pinned row's id) behind the choice; None for
    #: an env override or the default.
    row_id: str | None = None


def image_source(
    spec: EngineSpec,
    platform: Platform | None,
    *,
    pins=None,
    env: Mapping[str, str] | None = None,
    rows: list[catalog.ReleaseRow] | None = None,
) -> ImageChoice | None:
    """The image *spec* runs on *platform*, with where it came from, or None
    when the platform is known and nothing covers it. ``pins`` is an
    `EnginePinStore` (None: the catalog alone); ``rows`` lets a caller that
    already loaded the catalog pass it in."""
    env = os.environ if env is None else env
    override = env.get(spec.default_image_env)
    if override:
        return ImageChoice(override, "env")
    if platform is None:
        return ImageChoice(spec.default_image, "default")
    if pins is not None:
        current, _ = pins.get(spec.name)
        if current is not None and any(platform.covers_key(k) for k in current.platforms):
            return ImageChoice(current.image, "pin", current.id)
    row = catalog.select(spec.name, platform, rows=rows)
    if row is not None:
        return ImageChoice(row.image, "catalog", row.id)
    return None


def choice_for(
    spec: EngineSpec,
    platform: Platform | None,
    *,
    pins=None,
    env: Mapping[str, str] | None = None,
) -> ImageChoice:
    """`image_source`, never None: a known platform nothing covers falls
    back to the engine's own default with source ``"default"``. For a caller
    that must name SOME image (a preview, the capacity screen); the launch
    path has already refused that platform through `platform_refusal`."""
    choice = image_source(spec, platform, pins=pins, env=env)
    return choice if choice is not None else ImageChoice(spec.default_image, "default")


def image_for(
    spec: EngineSpec,
    arch: str = "",
    env: Mapping[str, str] | None = None,
    *,
    pins=None,
) -> str:
    """The image for a machine known only by *arch* (``""``: not even that).
    `choice_for` over `Platform.loose`, image alone."""
    return choice_for(spec, Platform.loose(arch), pins=pins, env=env).image


__all__ = ["ImageChoice", "SOURCES", "choice_for", "image_for", "image_source"]
