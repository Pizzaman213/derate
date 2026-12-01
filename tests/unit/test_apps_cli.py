"""`python3 -m backend.serving.apps`: new, check and render, end to end."""

from __future__ import annotations

import shutil

import pytest

from backend.serving.apps import cli
from backend.serving.apps.catalog import builtin_root

from tests.unit.test_apps_media import png


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(builtin_root() / "_template", tmp_path / "_template")
    monkeypatch.setenv("DERATE_APPS_DIR", str(tmp_path))
    return tmp_path


def test_new_scaffolds_a_folder_with_the_id_and_title(root, capsys):
    assert cli.main(["new", "demo-app", "--title", "Demo App"]) == 0
    text = (root / "demo-app" / "app.yaml").read_text()
    assert "id: demo-app" in text and 'title: "Demo App"' in text
    assert (root / "demo-app" / "README.md").is_file() and (root / "demo-app" / "CHANGELOG.md").is_file()
    assert "check demo-app" in capsys.readouterr().out


def test_new_refuses_a_bad_id_and_an_existing_folder(root):
    assert cli.main(["new", "Bad_Id"]) == 2
    assert cli.main(["new", "demo"]) == 0
    assert cli.main(["new", "demo"]) == 2


def test_check_lists_what_a_new_app_is_missing_then_passes(root, capsys):
    cli.main(["new", "demo"])
    capsys.readouterr()
    assert cli.main(["check", "demo"]) == 1
    out = capsys.readouterr().out
    assert "icon.png or icon.svg is missing" in out and "no usable picture" in out
    (root / "demo" / "icon.png").write_bytes(png(256, 256))
    (root / "demo" / "screenshots" / "01-main.png").write_bytes(png(1440, 900))
    assert cli.main(["check", "demo"]) == 0
    assert "demo: clean" in capsys.readouterr().out


def test_check_reports_a_broken_manifest(root, capsys):
    cli.main(["new", "demo"])
    (root / "demo" / "app.yaml").write_text("schema: 1\nid: demo\nprivileged: true\n")
    capsys.readouterr()
    assert cli.main(["check", "demo"]) == 1
    assert "`privileged` is refused" in capsys.readouterr().out


def test_render_shows_what_reaches_the_container_and_no_real_key(root, capsys):
    cli.main(["new", "demo"])
    capsys.readouterr()
    assert cli.main(["render", "demo", "--model", "Qwen/Qwen3-4B"]) == 0
    out = capsys.readouterr().out
    assert "OPENAI_API_BASE_URL=http://127.0.0.1:8080/v1" in out and "DEFAULT_MODEL=Qwen/Qwen3-4B" in out
    assert cli.PLACEHOLDER_KEY in out


@pytest.mark.parametrize("title", ["A\\1 B", "x\nimage: evil/evil:1", "🙂 emoji", "bad\udcffutf8"])
def test_a_title_cannot_break_or_inject_into_the_manifest(root, title):
    code = cli.main(["new", "demo", "--title", title])
    if code == 0:
        from backend.serving.apps.spec import parse_text

        spec = parse_text((root / "demo" / "app.yaml").read_text(), folder=root / "demo")
        assert spec.title == title and spec.image != "evil/evil:1"
    else:
        assert code == 2 and not (root / "demo").exists()
