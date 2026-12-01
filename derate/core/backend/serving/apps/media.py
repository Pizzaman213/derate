"""An app's pictures and pages: the icon, the screenshots, README and CHANGELOG.

Found by name, so `app.yaml` carries no paths: `icon.svg|png|webp|jpg` at the
folder root, `screenshots/*` in filename order (the manifest's `screenshots:`
list may caption and reorder them), `README.md` and `CHANGELOG.md`.

**The bytes decide what a file is.** Every image is sniffed with
``providers/catalog/logos.py::sniff`` -- the rule that already keeps an HTML
error page from being served as a provider logo -- and its dimensions are read
from its own header here, standard library only. A file whose extension and
bytes disagree is refused, because the type derate serves is the type it
recognised. SVG is allowed for the icon only; it is served under
``headers.CSP_SVG`` (no script, sandboxed) and drawn through ``<img>``.

**The same rules check a file on disk and an upload**, so a picture the form
accepts is one `check` would accept in a folder, and the other way round.
"""

from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from backend.serving.providers.catalog.logos import sniff

from .spec import MAX_DEFINITION_BYTES, MAX_SCREENSHOTS

ICON_MAX_BYTES = 256 * 1024
SCREENSHOT_MAX_BYTES = 1024 * 1024
ICON_MIN_PX = 128
ICON_MAX_PX = 1024
SCREENSHOT_MIN_WIDTH = 800
#: An upper bound as well as a lower one: a 1 MiB PNG may DECLARE 4 billion
#: pixels a side, and every browser that opens /apps would try to decode it.
SCREENSHOT_MAX_WIDTH = 3840
SCREENSHOT_MAX_HEIGHT = 2400

ICON_TYPES = frozenset({"image/png", "image/webp", "image/jpeg", "image/svg+xml"})
SCREENSHOT_TYPES = frozenset({"image/png", "image/webp", "image/jpeg"})
EXTENSIONS = {
    "image/png": (".png",),
    "image/webp": (".webp",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/svg+xml": (".svg",),
}
SCREENSHOT_EXTENSIONS = tuple(e for t in sorted(SCREENSHOT_TYPES) for e in EXTENSIONS[t])
SCREENSHOT_NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}(" + "|".join(re.escape(e) for e in SCREENSHOT_EXTENSIONS) + r")$",
    re.IGNORECASE,
)


def limits() -> dict:
    """The numbers the form checks against before it uploads, published in
    `GET /api/apps` so the browser never keeps a second copy of them."""
    return {
        "icon_types": sorted(ICON_TYPES),
        "icon_max_bytes": ICON_MAX_BYTES,
        "icon_min_px": ICON_MIN_PX,
        "icon_max_px": ICON_MAX_PX,
        "screenshot_types": sorted(SCREENSHOT_TYPES),
        "screenshot_max_bytes": SCREENSHOT_MAX_BYTES,
        "screenshot_min_width": SCREENSHOT_MIN_WIDTH,
        "screenshot_max_width": SCREENSHOT_MAX_WIDTH,
        "screenshot_max_height": SCREENSHOT_MAX_HEIGHT,
        "max_screenshots": MAX_SCREENSHOTS,
    }


class MediaError(ValueError):
    """A picture that cannot be used; the message says why, in one sentence."""


@dataclass(frozen=True)
class Image:
    name: str
    path: Path
    mime: str
    width: int | None
    height: int | None
    sha: str

    def payload_dims(self) -> dict:
        return {"width": self.width or 0, "height": self.height or 0}


@dataclass(frozen=True)
class AppMedia:
    icon: Image | None = None
    screenshots: tuple[tuple[Image, str], ...] = ()
    readme: Path | None = None
    changelog: Path | None = None
    problems: tuple[str, ...] = field(default=())


# -- dimensions, from the file's own header --------------------------------------


def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) >= 24 and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        (length,) = struct.unpack(">H", data[i + 2:i + 4])
        # SOF0..SOF15 except DHT (C4), JPG (C8) and DAC (CC) carry the size.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        i += 2 + length
    return None


def _webp_size(data: bytes) -> tuple[int, int] | None:
    chunk = data[12:16]
    if chunk == b"VP8 " and len(data) >= 30:
        w, h = struct.unpack("<HH", data[26:30])
        return w & 0x3FFF, h & 0x3FFF
    if chunk == b"VP8L" and len(data) >= 25:
        b = data[21:25]
        w = 1 + (((b[1] & 0x3F) << 8) | b[0])
        h = 1 + (((b[3] & 0x0F) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
        return w, h
    if chunk == b"VP8X" and len(data) >= 30:
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return w, h
    return None


_SVG_VIEWBOX = re.compile(rb'viewBox\s*=\s*["\']\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)')


def _svg_size(data: bytes) -> tuple[int, int] | None:
    m = _SVG_VIEWBOX.search(data[:4096])
    if not m:
        return None
    try:
        w, h = float(m.group(1)), float(m.group(2))
    except ValueError:
        return None
    # A 400-digit viewBox is inf, and round(inf) raises; an absurd one is no size.
    if not (0 < w < 100_000 and 0 < h < 100_000):
        return None
    return round(w), round(h)


def describe(data: bytes) -> tuple[str | None, int | None, int | None]:
    """``(mime, width, height)`` read from the bytes; any part may be None."""
    mime = sniff(data[:1024])
    size = {
        "image/png": _png_size,
        "image/jpeg": _jpeg_size,
        "image/webp": _webp_size,
        "image/svg+xml": _svg_size,
    }.get(mime or "", lambda _d: None)(data)
    return mime, (size[0] if size else None), (size[1] if size else None)


# -- the two rules -----------------------------------------------------------------


def check_icon(data: bytes, *, name: str = "icon") -> tuple[str, int | None, int | None]:
    if len(data) > ICON_MAX_BYTES:
        raise MediaError(f"The icon is {len(data) // 1024} KiB; at most {ICON_MAX_BYTES // 1024} KiB.")
    mime, w, h = describe(data)
    if mime not in ICON_TYPES:
        raise MediaError("The icon must be a PNG, WebP, JPEG or SVG image (read from its bytes, not its name).")
    _matches_name(mime, name)
    if mime != "image/svg+xml":
        if not w or not h:
            raise MediaError("The icon's size could not be read from the file.")
        if w != h:
            raise MediaError(f"The icon is {w}x{h}; it must be square.")
        if w < ICON_MIN_PX:
            raise MediaError(f"The icon is {w}x{h}; it must be at least {ICON_MIN_PX}x{ICON_MIN_PX}.")
        if w > ICON_MAX_PX:
            raise MediaError(f"The icon is {w}x{h}; it must be at most {ICON_MAX_PX}x{ICON_MAX_PX}.")
    elif w is not None and h is not None and w != h:
        raise MediaError(f"The icon's viewBox is {w}x{h}; it must be square.")
    return mime, w, h


def check_screenshot(data: bytes, *, name: str = "screenshot") -> tuple[str, int, int]:
    if len(data) > SCREENSHOT_MAX_BYTES:
        raise MediaError(
            f"{name} is {len(data) // 1024} KiB; a screenshot is at most {SCREENSHOT_MAX_BYTES // 1024} KiB."
        )
    mime, w, h = describe(data)
    if mime not in SCREENSHOT_TYPES:
        raise MediaError(f"{name} must be a PNG, WebP or JPEG image (read from its bytes, not its name).")
    _matches_name(mime, name)
    if not w or not h:
        raise MediaError(f"{name}'s size could not be read from the file.")
    if w < SCREENSHOT_MIN_WIDTH:
        raise MediaError(f"{name} is {w}x{h}; a screenshot must be at least {SCREENSHOT_MIN_WIDTH} pixels wide.")
    if w > SCREENSHOT_MAX_WIDTH or h > SCREENSHOT_MAX_HEIGHT:
        raise MediaError(
            f"{name} is {w}x{h}; a screenshot is at most {SCREENSHOT_MAX_WIDTH}x{SCREENSHOT_MAX_HEIGHT}."
        )
    return mime, w, h


def _matches_name(mime: str, name: str) -> None:
    if "." not in name:
        return
    if not name.lower().endswith(EXTENSIONS[mime]):
        raise MediaError(f"{name} is named like one kind of image and is actually {mime}; rename it.")


# -- the folder ----------------------------------------------------------------------


def shown(name: str) -> str:
    """A file name safe to put in a sentence and in JSON. A name that is not
    valid UTF-8 arrives surrogate-escaped and would make the whole Apps
    listing fail to encode; it is shown escaped instead."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def _inside(folder: Path, path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(folder.resolve()) and not path.is_symlink()
    except OSError:
        return False


def _read(path: Path, limit: int) -> bytes:
    with path.open("rb") as fh:
        return fh.read(limit + 1)


def scan(folder: Path | None, captions: dict[str, str]) -> AppMedia:
    """What *folder* carries. A bad file is a problem and is left out; it
    never stops the app itself from loading."""
    if folder is None or not folder.is_dir():
        return AppMedia()
    problems: list[str] = []
    icon = None
    icons = sorted(p for p in folder.glob("icon.*") if p.is_file())
    if len(icons) > 1:
        problems.append(f"has {len(icons)} icon files; keep one.")
    for path in icons[:1]:
        if path.name != shown(path.name):
            problems.append(f"{shown(path.name)} is not a plain file name; rename it icon.png or icon.svg.")
            continue
        if not _inside(folder, path):
            problems.append(f"{path.name} points outside the app's folder.")
            continue
        try:
            data = _read(path, ICON_MAX_BYTES)
            mime, w, h = check_icon(data, name=path.name)
            icon = Image(path.name, path, mime, w, h, hashlib.sha256(data).hexdigest()[:16])
        except MediaError as exc:
            problems.append(str(exc))
        except (OSError, ValueError, OverflowError) as exc:
            # One unreadable or malformed file is a problem on its card, never
            # a catalog that will not load -- that would take Stop and Remove
            # down with it.
            problems.append(f"{path.name} could not be read: {exc}")
    shots: list[tuple[Image, str]] = []
    shot_dir = folder / "screenshots"
    try:
        files = (
            sorted(
                p for p in shot_dir.iterdir()
                if p.is_file() and not p.name.startswith(".") and p.suffix.lower() != ".md"
            )
            if shot_dir.is_dir() and _inside(folder, shot_dir) else []
        )
    except OSError as exc:
        problems.append(f"screenshots/ could not be read: {exc}")
        files = []
    by_name = {p.name: p for p in files}
    order = [n for n in captions if n in by_name] + [p.name for p in files if p.name not in captions]
    for name in captions:
        if name not in by_name:
            problems.append(f"screenshots/{name} is captioned in app.yaml but is not in the folder.")
    if len(order) > MAX_SCREENSHOTS:
        problems.append(f"has {len(order)} screenshots; the first {MAX_SCREENSHOTS} are shown.")
    for name in order[:MAX_SCREENSHOTS]:
        path = by_name[name]
        if not SCREENSHOT_NAME_RE.match(name) or not _inside(folder, path):
            problems.append(f"screenshots/{shown(name)} is not a plain image file name inside the folder.")
            continue
        try:
            data = _read(path, SCREENSHOT_MAX_BYTES)
            mime, w, h = check_screenshot(data, name=f"screenshots/{name}")
        except MediaError as exc:
            problems.append(str(exc))
            continue
        except (OSError, ValueError, OverflowError) as exc:
            problems.append(f"screenshots/{name} could not be read: {exc}")
            continue
        shots.append((Image(name, path, mime, w, h, hashlib.sha256(data).hexdigest()[:16]), captions.get(name, "")))
    readme = folder / "README.md"
    changelog = folder / "CHANGELOG.md"
    return AppMedia(
        icon=icon,
        screenshots=tuple(shots),
        readme=readme if readme.is_file() and _inside(folder, readme) else None,
        changelog=changelog if changelog.is_file() and _inside(folder, changelog) else None,
        problems=tuple(problems),
    )


def builtin_gaps(spec, found: AppMedia) -> list[str]:
    """What a BUILT-IN app is missing: it is the reference others copy, so it
    ships every part. One rule, used by `check` and by the catalog test, so the
    developer's check and the suite cannot disagree."""
    from .spec import image_is_pinned

    gaps = []
    if found.readme is None:
        gaps.append("README.md is missing; a built-in app ships one.")
    if found.icon is None:
        gaps.append("icon.png or icon.svg is missing; a built-in app ships one.")
    if not found.screenshots:
        gaps.append("screenshots/ has no usable picture; a built-in app ships at least one.")
    if not spec.version_tested:
        gaps.append("version.tested is missing; say which tag you ran.")
    if not spec.links.get("homepage"):
        gaps.append("links.homepage is missing; give the app's homepage.")
    if not image_is_pinned(spec.declared_image or spec.image):
        gaps.append(f"{spec.image} is not pinned to a tag or digest.")
    if "arm64" not in spec.arch:
        gaps.append("`arch` does not list arm64; a DGX Spark is arm64, so a built-in app must run there.")
    return gaps


def read_text(path: Path | None) -> str | None:
    """A README or CHANGELOG, capped; a file over the cap is cut, and says so."""
    if path is None:
        return None
    try:
        data = _read(path, MAX_DEFINITION_BYTES)
    except OSError:
        return None
    text = data[:MAX_DEFINITION_BYTES].decode("utf-8", "replace")
    if len(data) > MAX_DEFINITION_BYTES:
        text += "\n\n(The rest of this file is past 64 KiB and is not shown.)"
    return text


_HEADING = re.compile(r"^#{1,3}\s+(.*)$")


def changelog_section(text: str | None, version: str | None) -> str | None:
    """The section whose heading names *version*, else the newest section."""
    if not text:
        return None
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        m = _HEADING.match(line)
        if m and line.startswith("##"):
            sections.append((m.group(1).strip(), [line]))
        elif sections:
            sections[-1][1].append(line)
    if not sections:
        return text.strip() or None
    # The heading is dropped: the screen titles the panel "What's new in <v>".
    chosen = sections[0][1]
    if version:
        bare = version.lstrip("vV")
        for heading, lines in sections:
            if re.search(rf"\bv?{re.escape(bare)}\b", heading):
                chosen = lines
                break
    return "\n".join(chosen[1:]).strip() or None
