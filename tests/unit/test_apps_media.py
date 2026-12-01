"""An app's pictures and pages: the rules, the folder scan, and uploads.

Images are built here byte by byte, so the dimension reader is checked against
the format's own header layout rather than against itself.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pytest

from backend.serving.apps import media
from backend.serving.apps.media import MediaError, changelog_section, check_icon, check_screenshot, describe, scan


def png(w: int, h: int, pad: int = 0) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", b"\x00" * pad) + chunk(b"IEND", b"")


def jpeg(w: int, h: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def webp_vp8x(w: int, h: int) -> bytes:
    payload = b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", 4 + len(payload)) + b"WEBP" + payload


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle r="10"/></svg>'


# -- reading the header --------------------------------------------------------------


@pytest.mark.parametrize(
    "data, want",
    [
        (png(1440, 900), ("image/png", 1440, 900)),
        (jpeg(1280, 800), ("image/jpeg", 1280, 800)),
        (webp_vp8x(1600, 1000), ("image/webp", 1600, 1000)),
        (SVG, ("image/svg+xml", 64, 64)),
        (b"<html><svg></svg></html>", (None, None, None)),
    ],
)
def test_the_bytes_say_what_and_how_big(data, want):
    assert describe(data) == want


# -- the rules ---------------------------------------------------------------------------


def test_a_good_icon_and_screenshot_pass():
    assert check_icon(png(256, 256), name="icon.png") == ("image/png", 256, 256)
    assert check_icon(SVG, name="icon.svg")[0] == "image/svg+xml"
    assert check_screenshot(png(1440, 900), name="01.png") == ("image/png", 1440, 900)


@pytest.mark.parametrize(
    "data, name, why",
    [
        (png(256, 200), "icon.png", "must be square"),
        (png(64, 64), "icon.png", "at least 128x128"),
        (SVG, "icon.png", r"actually image/svg\+xml"),
        (png(256, 256, pad=300 * 1024), "icon.png", "at most 256 KiB"),
        (b"<html>not an image</html>", "icon.png", "PNG, WebP, JPEG or SVG"),
    ],
)
def test_an_icon_is_refused_with_its_reason(data, name, why):
    with pytest.raises(MediaError, match=why):
        check_icon(data, name=name)


@pytest.mark.parametrize(
    "data, name, why",
    [
        (png(640, 400), "01.png", "at least 800 pixels wide"),
        (SVG, "01.svg", "PNG, WebP or JPEG"),
        (png(1440, 900, pad=1100 * 1024), "01.png", "at most 1024 KiB"),
        (jpeg(1440, 900), "01.png", "actually image/jpeg"),
    ],
)
def test_a_screenshot_is_refused_with_its_reason(data, name, why):
    with pytest.raises(MediaError, match=why):
        check_screenshot(data, name=name)


# -- the folder --------------------------------------------------------------------------


def _app(tmp_path: Path) -> Path:
    folder = tmp_path / "demo"
    (folder / "screenshots").mkdir(parents=True)
    return folder


def test_scan_finds_by_name_and_orders_by_caption_then_filename(tmp_path):
    folder = _app(tmp_path)
    (folder / "icon.png").write_bytes(png(256, 256))
    for name in ("01-a.png", "02-b.png", "03-c.png"):
        (folder / "screenshots" / name).write_bytes(png(1440, 900))
    (folder / "screenshots" / "README.md").write_text("not shown")
    (folder / "README.md").write_text("# Demo")
    found = scan(folder, {"03-c.png": "Third first"})
    assert found.problems == ()
    assert found.icon.mime == "image/png" and found.readme is not None and found.changelog is None
    assert [(i.name, c) for i, c in found.screenshots] == [("03-c.png", "Third first"), ("01-a.png", ""), ("02-b.png", "")]


def test_a_bad_picture_is_a_problem_and_is_left_out(tmp_path):
    folder = _app(tmp_path)
    (folder / "icon.png").write_bytes(png(64, 64))
    (folder / "screenshots" / "01.png").write_bytes(png(1440, 900))
    (folder / "screenshots" / "02.png").write_bytes(SVG)
    found = scan(folder, {"missing.png": "x"})
    assert found.icon is None
    assert [i.name for i, _ in found.screenshots] == ["01.png"]
    text = " ".join(found.problems)
    assert "128x128" in text and "02.png" in text and "missing.png is captioned" in text


def test_a_symlink_out_of_the_folder_is_refused(tmp_path):
    folder = _app(tmp_path)
    outside = tmp_path / "secret.png"
    outside.write_bytes(png(1440, 900))
    (folder / "screenshots" / "01.png").symlink_to(outside)
    (folder / "icon.png").symlink_to(outside)
    found = scan(folder, {})
    assert found.screenshots == () and found.icon is None
    assert len(found.problems) == 2


def test_more_than_six_screenshots_shows_six(tmp_path):
    folder = _app(tmp_path)
    for n in range(8):
        (folder / "screenshots" / f"{n:02d}.png").write_bytes(png(1440, 900))
    found = scan(folder, {})
    assert len(found.screenshots) == 6 and any("first 6" in p for p in found.problems)


def test_the_changelog_section_for_the_tested_version():
    text = "# Changelog\n\n## v0.24.0\n- newer\n\n## v0.23.5\n- the tested one\n"
    assert changelog_section(text, "v0.23.5") == "- the tested one"
    assert changelog_section(text, "0.23.5") == "- the tested one"
    assert changelog_section(text, "v9.9.9") == "- newer"
    assert changelog_section(None, "v1") is None


def test_a_long_readme_is_cut_and_says_so(tmp_path):
    path = tmp_path / "README.md"
    path.write_text("x" * (media.MAX_DEFINITION_BYTES + 10))
    text = media.read_text(path)
    assert text.endswith("past 64 KiB and is not shown.)")


def test_a_malformed_file_on_disk_is_a_problem_never_a_crash(tmp_path):
    """One bad file must never stop the catalog loading: Stop and Remove ride on it."""
    folder = _app(tmp_path)
    huge = "9" * 400
    (folder / "icon.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {huge} {huge}"/>')
    (folder / "screenshots" / b"\xff\xfe.png".decode("utf-8", "surrogateescape")).write_bytes(png(1440, 900))
    found = scan(folder, {})
    import json
    json.dumps(list(found.problems))  # encodable: no lone surrogates reach the listing
    assert found.screenshots == () and len(found.problems) == 1


def test_an_unreadable_icon_is_a_problem(tmp_path):
    import os
    folder = _app(tmp_path)
    icon = folder / "icon.png"
    icon.write_bytes(png(256, 256))
    os.chmod(icon, 0)
    try:
        if os.access(icon, os.R_OK):
            pytest.skip("running as a user that reads a 000 file")
        found = scan(folder, {})
        assert found.icon is None and "could not be read" in found.problems[0]
    finally:
        os.chmod(icon, 0o644)


@pytest.mark.parametrize("data", [png(900, 0), png(0, 900), png(4294967295, 1)])
def test_zero_or_absurd_sizes_are_refused(data):
    with pytest.raises(MediaError):
        check_screenshot(data, name="01.png")


def test_the_store_never_follows_a_planted_temp_symlink(tmp_path):
    from backend.serving.apps.store import AppStore

    store = AppStore(tmp_path / "apps.json", tmp_path / "custom")
    folder = tmp_path / "custom" / "demo"
    folder.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    (folder / ".icon.png.part").symlink_to(victim)
    store.write_bytes(folder / "icon.png", png(256, 256))
    assert victim.read_text() == "keep me"
    assert not (folder / "icon.png").is_symlink()
