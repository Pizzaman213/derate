"""The app catalog: every shipped folder loads, and every rule refuses.

`derate/apps/` is data, so this file is its gate: a new app folder is checked
the moment it lands, and each rule the loader enforces has a case here that
fails if the rule stops refusing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from backend.serving.apps.catalog import builtin_root, load_catalog
from backend.serving.apps.render import Values, render
from backend.serving.apps.spec import SpecError, image_is_pinned, parse_text, reserved_ports

ROOT = builtin_root()

MINIMAL = """\
schema: 1
id: demo
title: Demo
image: ghcr.io/example/demo:1.0.0
ui: {port: 3100}
"""


def _write(folder: Path, text: str, files: dict[str, str] | None = None) -> Path:
    folder.mkdir(parents=True)
    (folder / "app.yaml").write_text(text)
    for rel, body in (files or {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return folder


def _problems(text: str, **kw) -> list[str]:
    with pytest.raises(SpecError) as exc:
        parse_text(text, **kw)
    return exc.value.problems


# -- the shipped catalog ------------------------------------------------------


def test_the_builtin_catalog_is_beside_core():
    assert ROOT.name == "apps" and ROOT.parent.name == "derate"
    assert (ROOT.parent / "core" / "backend").is_dir()


def test_every_shipped_app_loads_clean(tmp_path):
    catalog = load_catalog(ROOT, tmp_path / "none")
    assert catalog.problems == ()
    folders = sorted(p.name for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))
    assert sorted(catalog.specs) == folders
    assert {"hermes", "open-webui"} <= set(catalog.specs)


def test_the_template_is_a_valid_definition():
    text = (ROOT / "_template" / "app.yaml").read_text()
    spec = parse_text(text, source="builtin")
    assert spec.id == "template"


def test_template_folders_are_never_listed(tmp_path):
    assert "template" not in load_catalog(ROOT, tmp_path / "none").specs


@pytest.mark.parametrize("app_id", sorted(p.name for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith("_")))
def test_shipped_apps_are_pinned_and_run_here(app_id):
    spec = load_catalog(ROOT, Path("/nonexistent")).specs[app_id]
    assert image_is_pinned(spec.declared_image)
    assert "arm64" in spec.arch, "a DGX Spark is arm64; an entry that cannot run here should not ship"


@pytest.mark.parametrize("app_id", sorted(p.name for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith("_")))
def test_shipped_apps_carry_the_whole_package(app_id):
    """A built-in app is the reference people copy: it ships every part. The
    same rule `check` applies, so the two cannot disagree."""
    from backend.serving.apps.media import builtin_gaps
    from backend.serving.apps.spec import CATEGORIES

    catalog = load_catalog(ROOT, Path("/nonexistent"))
    spec, found = catalog.specs[app_id], catalog.media[app_id]
    assert found.problems == ()
    assert builtin_gaps(spec, found) == []
    assert spec.category in CATEGORIES


def test_the_new_keys_load():
    spec = parse_text(MINIMAL + (
        "category: agent\ntags: [memory, tools]\nlinks: {homepage: https://x.example, docs: https://x.example/d}\n"
        "version: {tested: v1.2.3, date: 2026-11-28}\nscreenshots: [{file: 01.png, caption: \"One, two\"}]\n"
    ))
    assert (spec.category, spec.tags, spec.version_tested, spec.version_date) == ("agent", ("memory", "tools"), "v1.2.3", "2026-11-28")
    assert spec.links == {"homepage": "https://x.example", "docs": "https://x.example/d"}
    assert spec.screenshot_captions == {"01.png": "One, two"}


@pytest.mark.parametrize(
    "extra, why",
    [
        ("screenshots: [{file: 01.png, caption: \"\\e[31mred\"}]\n", "control character"),
        ("screenshots: [{file: 01.png, caption: \"\\u202Eevil\"}]\n", "control character"),
        ("screenshots: [{file: 01.png}, {file: 01.png}]\n", "lists 01.png twice"),
        ("blurb: \"\\e[31mred\"\n", "`blurb` has a control character"),
        ("category: games\n", "`category` must be one of"),
        ("tags: [Big Tag]\n", "lowercase"),
        ("links: {homepage: http://x.example}\n", "https://"),
        ("links: {blog: https://x.example}\n", "`links.blog` is not a key"),
        ("version: {tested: 'v1 2'}\n", "`version.tested`"),
        ("screenshots: [{file: ../x.png}]\n", "file name inside screenshots"),
        ("homepage: https://x.example\n", "`homepage` is not a key"),
        ("login: {user_env: U, password_env: P, reset: maybe}\n", "`login.reset` must be true or false."),
    ],
)
def test_the_new_keys_refuse_with_reasons(extra, why):
    assert any(why in p for p in _problems(MINIMAL + extra))


def test_no_shipped_file_names_a_derate_variable():
    """test_single_source scans .yaml for DERATE_* and would demand each be
    declared; an app's own variables must never look like derate's."""
    for path in ROOT.rglob("*"):
        if path.is_file() and path.suffix not in (".md", ".png", ".webp", ".jpg", ".jpeg"):
            assert not re.search(r"\bDERATE_[A-Z0-9_]+", path.read_text()), path


def test_hermes_carries_its_model_through_the_config_file():
    spec = load_catalog(ROOT, Path("/nonexistent")).specs["hermes"]
    assert spec.data == "/opt/data"
    assert "provider: custom" in spec.files["config.yaml"]
    assert "{{api_key}}" in spec.files[".env"] and "{{api_key}}" not in spec.files["config.yaml"]
    assert spec.needs_tools and spec.min_context == 64000
    assert spec.has_login and spec.ui_port == 9119


def test_open_webui_is_handed_its_key_and_port_through_the_environment():
    """Its key arrives in env on every start (so a renewal reaches it), the
    port it listens on is the port derate opens, and its login is read once."""
    spec = load_catalog(ROOT, Path("/nonexistent")).specs["open-webui"]
    assert spec.env["OPENAI_API_KEY"] == "{{api_key}}" and not spec.files
    assert spec.env["ENABLE_PERSISTENT_CONFIG"].lower() == "false"
    assert spec.env["PORT"] == str(spec.ui_port)
    assert spec.has_login and spec.login_reset is False
    assert spec.needs_tools and not spec.min_context


def test_openclaw_listens_where_derate_opens_it():
    """Its port is in app.yaml once and in its config file twice, and there is
    no placeholder for it: a missed one is a page that never answers, or one
    that refuses the address the Open button uses."""
    spec = load_catalog(ROOT, Path("/nonexistent")).specs["openclaw"]
    values = Values("http://127.0.0.1:8088/v1", "the-key", "m", 65536)
    text = render(spec, values, login=("derate", "pw")).files["openclaw.json"]
    gateway = json.loads(text)["gateway"]
    assert gateway["port"] == spec.ui_port
    assert gateway["controlUi"]["allowedOrigins"] == [f"http://${{HOSTNAME}}:{spec.ui_port}"]
    assert gateway["auth"]["mode"] == "password" and "the-key" not in text


# -- the rules ----------------------------------------------------------------


def test_a_minimal_definition_loads():
    spec = parse_text(MINIMAL)
    assert (spec.id, spec.ui_port, spec.ui_path, spec.data) == ("demo", 3100, "/", None)
    assert spec.container == "derate-app-demo" and spec.volume == "derate-app-demo-data"


def test_an_unknown_key_is_refused():
    assert any("`colour`" in p for p in _problems(MINIMAL + "colour: red\n"))


@pytest.mark.parametrize("key", ["volumes", "privileged", "devices", "network_mode", "cap_add", "ports", "user", "gpus"])
def test_a_compose_habit_is_refused_with_its_reason(key):
    problems = _problems(MINIMAL + f"{key}: x\n")
    assert any(p.startswith(f"`{key}` is refused:") for p in problems), problems


@pytest.mark.parametrize("image", ["ghcr.io/x/y", "ghcr.io/x/y:latest", "localhost:5000/y"])
def test_an_unpinned_image_is_refused(image):
    text = MINIMAL.replace("ghcr.io/example/demo:1.0.0", image)
    assert any("not pinned" in p for p in _problems(text))


def test_a_digest_is_pinned():
    assert image_is_pinned("ghcr.io/x/y@sha256:" + "a" * 64)
    assert image_is_pinned("localhost:5000/y:2.1")


def test_an_unknown_placeholder_is_refused_wherever_it_is():
    text = MINIMAL + "env:\n  A: '{{modle}}'\ncommand: ['--x={{url}}']\n"
    problems = _problems(text)
    assert any("`env.A` uses {{modle}}" in p for p in problems)
    assert any("`command[0]` uses {{url}}" in p for p in problems)


def test_placeholders_are_allowed_in_env_and_command():
    spec = parse_text(MINIMAL + "env:\n  KEY: '{{api_key}}'\ncommand: ['--model={{model}}']\n")
    assert spec.placeholders() == {"api_key", "model"}


@pytest.mark.parametrize("port", [8081, 8100, 8299, 47100, 29555, 18515, 5201, 1455])
def test_a_port_derate_uses_is_refused(port):
    assert port in reserved_ports()
    assert any("derate itself uses" in p for p in _problems(MINIMAL.replace("3100", str(port))))


def test_the_reserved_ports_are_read_from_their_owners():
    from backend.cluster.links.probe_server import DEFAULT_PROBE_PORT
    from backend.cluster.registry.config import DEFAULT_AGENT_PORT

    assert {DEFAULT_AGENT_PORT, DEFAULT_PROBE_PORT} <= reserved_ports()
    assert 8300 not in reserved_ports() and 3100 not in reserved_ports()


def test_the_key_never_goes_on_a_command_line():
    problems = _problems(MINIMAL + "command: ['--key={{api_key}}']\n")
    assert any("readable by every user on the host" in p for p in problems)


@pytest.mark.parametrize("data", ["/a/../../etc", "/a/./b", "/", "relative", "/a//b/.."])
def test_data_must_be_a_plain_absolute_folder(data):
    assert any("`data` must be" in p for p in _problems(MINIMAL + f"data: '{data}'\n"))


@pytest.mark.parametrize("dest", ["../x", "a/../../x", "./x", "/abs", "a/./b"])
def test_a_file_destination_must_be_plain(dest):
    text = MINIMAL + f"data: /data\nfiles:\n  '{dest}': {{content: x}}\n"
    assert any("not a plain relative path" in p for p in _problems(text))


def test_a_gpu_cannot_be_asked_for_through_a_variable():
    assert any("never given a GPU" in p for p in _problems(MINIMAL + "env:\n  NVIDIA_VISIBLE_DEVICES: all\n"))


def test_a_path_cannot_be_a_file_and_a_folder():
    text = MINIMAL + "data: /d\nfiles:\n  a: {content: x}\n  a/b: {content: y}\n"
    assert any("also the folder of another file" in p for p in _problems(text))


def test_an_env_value_is_one_line():
    assert any("must be one line" in p for p in _problems(MINIMAL + 'env:\n  A: "x\\ny"\n'))


def test_a_variable_named_like_derates_is_refused():
    # Spelled in two halves: test_single_source would demand a whole one be declared.
    name = "DERATE" + "_SOMETHING"
    assert any("starts with DERATE_" in p for p in _problems(MINIMAL + f"env:\n  {name}: '1'\n"))


def test_files_need_data():
    text = MINIMAL + "files:\n  a.txt: {content: hi}\n"
    assert any("`data` is required" in p for p in _problems(text))


def test_inline_files_load_without_a_folder():
    spec = parse_text(MINIMAL + "data: /data\nfiles:\n  conf/a.txt: {content: 'model={{model}}'}\n")
    assert spec.files == {"conf/a.txt": "model={{model}}"}


def test_a_pasted_definition_cannot_name_a_file():
    text = MINIMAL + "data: /data\nfiles:\n  a.txt: files/a.txt\n"
    assert any("put the text inline" in p for p in _problems(text))


def test_a_file_outside_the_folder_is_refused(tmp_path):
    folder = _write(tmp_path / "demo", MINIMAL + "data: /data\nfiles:\n  a: ../secret\n")
    (tmp_path / "secret").write_text("x")
    assert any("inside the app's folder" in p for p in _problems((folder / "app.yaml").read_text(), folder=folder))


def test_a_destination_cannot_climb_out_of_data():
    text = MINIMAL + "data: /data\nfiles:\n  ../etc/passwd: {content: x}\n"
    assert any("not a plain relative path" in p for p in _problems(text))


def test_the_id_must_match_its_folder(tmp_path):
    folder = _write(tmp_path / "other", MINIMAL)
    assert any("must match" in p for p in _problems(MINIMAL, folder=folder))


def test_login_vars_cannot_also_be_set_in_env():
    text = MINIMAL + "login: {user_env: U, password_env: P}\nenv:\n  P: x\n"
    assert any("`login` names a variable" in p for p in _problems(text))


def test_every_problem_is_reported_at_once():
    problems = _problems("schema: 2\nid: Bad_Id\nimage: x\nprivileged: true\n")
    assert len(problems) >= 5


# -- the merge ----------------------------------------------------------------


def test_a_custom_app_replaces_a_builtin_and_says_so(tmp_path):
    builtin = tmp_path / "builtin"
    custom = tmp_path / "custom"
    _write(builtin / "demo", MINIMAL)
    _write(custom / "demo", MINIMAL.replace("Demo", "My Demo"))
    spec = load_catalog(builtin, custom).specs["demo"]
    assert (spec.title, spec.source, spec.overrides) == ("My Demo", "custom", True)


def test_a_broken_folder_is_reported_and_the_rest_still_load(tmp_path):
    builtin = tmp_path / "builtin"
    _write(builtin / "demo", MINIMAL)
    _write(builtin / "broken", "schema: 1\nid: broken\n")
    catalog = load_catalog(builtin, tmp_path / "none")
    assert list(catalog.specs) == ["demo"]
    assert {p.folder for p in catalog.problems} == {"broken"}


def test_two_apps_on_one_port_keep_the_first(tmp_path):
    builtin = tmp_path / "builtin"
    _write(builtin / "demo", MINIMAL)
    _write(builtin / "zeta", MINIMAL.replace("id: demo", "id: zeta"))
    catalog = load_catalog(builtin, tmp_path / "none")
    assert list(catalog.specs) == ["demo"]
    assert "which demo already uses" in catalog.problems[0].problem


def test_the_image_override_replaces_the_declared_image(tmp_path, monkeypatch):
    monkeypatch.setenv("DERATE_APP_DEMO_IMAGE", "registry.local/demo:9")
    _write(tmp_path / "b" / "demo", MINIMAL)
    spec = load_catalog(tmp_path / "b", tmp_path / "c").specs["demo"]
    assert spec.image == "registry.local/demo:9" and spec.declared_image == "ghcr.io/example/demo:1.0.0"
