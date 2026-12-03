"""`python3 -m backend.serving.apps`: the tools for adding an app.

Every command runs the same code the coordinator runs -- the parser, the media
rules, the renderer, the registry check -- so what passes here passes there.

    new <id> [--title T] [--custom]   scaffold derate/apps/<id>/ from _template/
    check <id|path> [--image]         every problem with a folder, at once
    render <id|path> --model M        exactly what the container would be given
    shots <id|path> --url U [...]     capture its screenshots from a running copy

`<id>` names a folder in derate/apps/ (or, with --custom, in the data dir's
apps/); anything containing a "/" is taken as a path to the folder.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import media as mediamod
from .catalog import builtin_root, custom_root
from .login import LOGIN_USER
from .media import builtin_gaps, scan
from .render import Values, render
from .spec import ID_RE, MAX_SCREENSHOTS, SpecError, parse_text, text_problem

#: What a built-in app must ship; a custom one may leave these out.
CHECKLIST = (
    "app.yaml: id, title, image (pinned tag), ui.port, category, tags, links, version",
    "README.md: what it is, what opens, what the model needs, where its data lives, licence",
    f"icon.png or icon.svg: square, {mediamod.ICON_MIN_PX}-{mediamod.ICON_MAX_PX} px, "
    f"at most {mediamod.ICON_MAX_BYTES // 1024} KiB",
    f"screenshots/: 1-{MAX_SCREENSHOTS} PNG/WebP/JPEG, {mediamod.SCREENSHOT_MIN_WIDTH}-"
    f"{mediamod.SCREENSHOT_MAX_WIDTH} px wide, at most {mediamod.SCREENSHOT_MAX_BYTES // 1024} KiB each "
    "(`shots` captures them from a running copy)",
    "CHANGELOG.md: a `## <version>` section for the tag you tested",
)


def _folder(target: str, custom: bool) -> Path:
    if "/" in target or target.startswith("."):
        return Path(target).resolve()
    return (custom_root() if custom else builtin_root()) / target


def _out(line: str = "") -> None:
    print(line)


# -- new -----------------------------------------------------------------------------


def cmd_new(args) -> int:
    if not ID_RE.match(args.id):
        _out(f"{args.id!r} is not an app id: 2-40 lowercase letters, digits and '-', starting with a letter.")
        return 2
    dest = _folder(args.id, args.custom)
    if dest.exists():
        _out(f"{dest} already exists; pick another id or edit that folder.")
        return 2
    title = (args.title or args.id.replace("-", " ").title()).strip()
    if not title or len(title) > 80 or text_problem(title):
        _out("--title must be one line of plain text, at most 80 characters.")
        return 2
    template = builtin_root() / "_template"
    shutil.copytree(template, dest)
    manifest = dest / "app.yaml"
    text = manifest.read_text(encoding="utf-8")
    # Replacement as a function: a title is text, never a regex template.
    text = re.sub(r"(?m)^id: \S+.*$", lambda _m: f"id: {args.id}", text, count=1)
    # ensure_ascii=False: an emoji stays one character; escaped, it would come
    # back from YAML as two lone surrogates.
    text = re.sub(r"(?m)^title: .*$", lambda _m: f"title: {json.dumps(title, ensure_ascii=False)}", text, count=1)
    manifest.write_text(text, encoding="utf-8")
    _out(f"Created {dest}")
    _out("Fill in, then run check until it is clean:")
    for item in CHECKLIST:
        _out(f"  - {item}")
    _out(f"  python3 -m backend.serving.apps check {args.id}{' --custom' if args.custom else ''} --image")
    return 0


# -- check -----------------------------------------------------------------------------


def _load(folder: Path):
    manifest = folder / "app.yaml"
    if not manifest.is_file():
        return None, [f"{folder} has no app.yaml."]
    try:
        return parse_text(manifest.read_text(encoding="utf-8"), folder=folder, source="builtin"), []
    except SpecError as exc:
        return None, exc.problems


def cmd_check(args) -> int:
    folder = _folder(args.target, args.custom)
    spec, problems = _load(folder)
    notes: list[str] = []
    if spec is not None:
        media = scan(folder, spec.screenshot_captions)
        problems += list(media.problems)
        built_in = not args.custom and folder.parent.resolve() == builtin_root().resolve()
        if built_in:
            problems += builtin_gaps(spec, media)
        if media.changelog is None:
            notes.append("No CHANGELOG.md: the card will show no 'What's new'.")
        if args.image:
            more, said = _image_findings(spec, built_in)
            problems += more
            notes += said
    for p in problems:
        _out(f"PROBLEM  {p}")
    for n in notes:
        _out(f"note     {n}")
    if problems:
        _out(f"{len(problems)} problem(s) in {folder}")
        return 1
    _out(f"{folder.name}: clean")
    return 0


def _image_findings(spec, built_in: bool) -> tuple[list[str], list[str]]:
    from backend.cluster.registry.probe import local_arch

    from .definitions import image_findings
    from .docker import Docker
    from .importer import registry_refusal

    return image_findings(
        spec, docker=Docker(), here=local_arch() or None,
        registry_check=lambda image: registry_refusal(image, private_ok=not built_in),
        built_in=built_in,
    )


# -- render -----------------------------------------------------------------------------


PLACEHOLDER_KEY = "derate-XXXXXXXXXX_PLACEHOLDER-NOT-A-REAL-KEY"


def cmd_render(args) -> int:
    folder = _folder(args.target, args.custom)
    spec, problems = _load(folder)
    if spec is None:
        for p in problems:
            _out(f"PROBLEM  {p}")
        return 1
    values = Values(args.base_url, PLACEHOLDER_KEY, args.model, args.context or spec.min_context or 8192)
    login = (LOGIN_USER, "<generated at install>") if spec.has_login else None
    try:
        rendered = render(spec, values, login=login)
    except ValueError as exc:
        _out(f"PROBLEM  {exc}")
        return 1
    _out(f"image    {spec.image}")
    _out(f"command  {' '.join(rendered.command) or '(the image default)'}")
    _out(f"volume   {spec.volume}:{spec.data}" if spec.data else "volume   (none)")
    _out(f"web page http://<this host>:{spec.ui_port}{spec.ui_path}")
    _out("env:")
    for name in sorted(rendered.env):
        _out(f"  {name}={rendered.env[name]}")
    for path, text in rendered.files.items():
        _out(f"--- {spec.data}/{path}")
        _out(text.rstrip("\n"))
    _out(f"(the key above is a placeholder; install mints the real one)")
    return 0


# -- shots -----------------------------------------------------------------------------


def cmd_shots(args) -> int:
    folder = _folder(args.target, args.custom)
    script = Path(__file__).resolve().parents[3] / "frontend" / "scripts" / "app-shots.mjs"
    if not script.is_file():
        _out(f"{script} is missing: run `shots` from a repo checkout; the image ships only the built UI.")
        return 2
    out = folder / "screenshots"
    out.mkdir(parents=True, exist_ok=True)
    argv = ["node", str(script), "--url", args.url, "--out", str(out),
            "--width", str(args.width), "--height", str(args.height)]
    if args.paths:
        argv += ["--paths", args.paths]
    if args.user:
        argv += ["--user", args.user, "--password-env", args.password_env]
    result = subprocess.run(argv, check=False)
    if result.returncode == 0:
        _out(f"Captured into {out}. Name and caption them in app.yaml `screenshots:`, then run check.")
    return result.returncode


# -- entry -----------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m backend.serving.apps", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new", help="scaffold an app folder from _template/")
    p.add_argument("id")
    p.add_argument("--title")
    p.add_argument("--custom", action="store_true", help="in the data dir's apps/, not derate/apps/")
    p.set_defaults(fn=cmd_new)

    p = sub.add_parser("check", help="every problem with a folder")
    p.add_argument("target")
    p.add_argument("--custom", action="store_true")
    p.add_argument("--image", action="store_true", help="also ask the registry whether the tag exists for arm64")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("render", help="what the container would be given")
    p.add_argument("target")
    p.add_argument("--custom", action="store_true")
    p.add_argument("--model", required=True)
    p.add_argument("--context", type=int)
    p.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    p.set_defaults(fn=cmd_render)

    p = sub.add_parser("shots", help="capture screenshots of a running copy")
    p.add_argument("target")
    p.add_argument("--custom", action="store_true")
    p.add_argument("--url", required=True, help="the running app's page, e.g. http://127.0.0.1:9119/")
    p.add_argument("--paths", help="comma-separated paths to capture, e.g. /,/chat,/config")
    p.add_argument("--user", help="basic-auth user, when the page asks for one")
    p.add_argument("--password-env", default="APP_PASSWORD", help="the variable holding that password")
    p.add_argument("--width", type=int, default=1440)
    p.add_argument("--height", type=int, default=900)
    p.set_defaults(fn=cmd_shots)

    args = parser.parse_args(argv)
    if getattr(args, "user", None) and not os.environ.get(args.password_env):
        print(f"--user needs the password in ${args.password_env}.")
        return 2
    return args.fn(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
