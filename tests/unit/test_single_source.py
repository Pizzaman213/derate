"""One fact, one home, and a red test when a copy stops agreeing.

``tests/unit/test_contracts.py`` pins the shapes. This pins everything derived from
them -- which is where the drift actually happened, because a shape has one
obvious home and a fact about a shape has none.

The pattern is not new here. ``test_modelcache.py`` already asserts that
``gateway.internal_api._TERMINAL_STATES`` equals ``deploy.fsm.TERMINAL``,
because that copy was made deliberately (a lazy import, for a reason its
comment gives) and somebody knew a deliberate copy still drifts. That single
assertion is generalised here: ``derate/core/backend/contracts/derived.py`` names
every such fact and every site that restates it, and this file does the
comparing.

Extend it by adding a row to ``derived.py``, not by adding an assertion here.

The second half does the same for environment variables, which have no import
graph at all: a name is a string in four languages, and nothing fails when two
of them disagree.
"""

from __future__ import annotations

import ast
import collections
import pathlib
import re

import pytest

from backend.core import envspec
from backend.contracts import derived
from backend.contracts.manifest import resolve

REPO = pathlib.Path(__file__).resolve().parents[2]

#: Directories that are not source: build output, caches, dependencies, and the
#: scratch trees the UI verifiers leave behind.
_SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", "dist", ".pytest_cache", "build",
    ".venv", "venv", ".mypy_cache", ".ruff_cache",
}

#: Where a variable can be read from. Markdown is deliberately excluded: a
#: document naming a variable that no longer exists is a documentation bug, and
#: failing this test on it would put the two problems in one place.
_SOURCE_SUFFIXES = {".py", ".sh", ".ts", ".tsx", ".mjs", ".yaml", ".yml"}
_SOURCE_NAMES = {"Dockerfile", "install.sh", "entrypoint.sh"}

_ENV_NAME = re.compile(r"\bDERATE_[A-Z0-9_]+\b")


def _source_files() -> list[pathlib.Path]:
    out = []
    for path in REPO.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO)
        if any(part in _SKIP_DIRS or part.startswith(".history-check") for part in rel.parts):
            continue
        # Claude Code's own worktrees (.gitignore: ".claude/worktrees/") are
        # other branches' checkouts too, for the same reason as .worktrees.
        if rel.parts[:2] == (".claude", "worktrees"):
            continue
        if path.suffix in _SOURCE_SUFFIXES or path.name in _SOURCE_NAMES:
            out.append(path)
    return out


# ---------------------------------------------------------------------------
# Derived facts: the canonical value, and everywhere it is copied
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fact", derived.FACTS, ids=lambda f: f.name)
def test_the_canonical_definition_resolves(fact):
    """A row naming a home that no longer exists is worse than no row."""
    resolve(fact.canonical)


def _members(value):
    if isinstance(value, dict):
        return set(value)
    if isinstance(value, (set, frozenset, tuple, list)):
        return set(value)
    return {value}


_COPIES = [
    (fact, copy) for fact in derived.FACTS for copy in fact.copies
]


@pytest.mark.parametrize(
    "fact,copy", _COPIES, ids=[f"{f.name}->{c}" for f, c in _COPIES]
)
def test_every_copy_still_agrees_with_its_canonical_definition(fact, copy):
    canonical = resolve(fact.canonical)
    other = resolve(copy)

    if fact.compare == "members":
        assert _members(other) == _members(canonical), (
            f"\n\n{copy} no longer names the same things as {fact.canonical}.\n"
            f"  only in {fact.canonical}: {_members(canonical) - _members(other)}\n"
            f"  only in {copy}: {_members(other) - _members(canonical)}\n\n"
            f"{fact.canonical} is the one that decides. Also check: "
            f"{', '.join(fact.restated_at) or '(nothing else listed)'}"
        )
    else:
        assert other == canonical, (
            f"\n\n{copy} has drifted from {fact.canonical}.\n"
            f"  {fact.canonical} = {canonical!r}\n"
            f"  {copy} = {other!r}\n\n"
            f"{fact.canonical} is the one that decides. Also check: "
            f"{', '.join(fact.restated_at) or '(nothing else listed)'}"
        )


def test_the_terminal_state_assertion_that_started_this_still_holds():
    """The seed. ``test_modelcache.py`` has asserted this since the copy was
    made; it is repeated here so that deleting that test does not silently
    remove the only check on the oldest known duplicate."""
    from backend.models.deploy import fsm
    from backend.serving.gateway.internal_api import _TERMINAL_STATES

    assert _TERMINAL_STATES == fsm.TERMINAL


# ---------------------------------------------------------------------------
# Environment variables: no import graph, so a grep is the import graph
# ---------------------------------------------------------------------------


def test_every_environment_variable_in_the_tree_is_declared():
    undeclared: dict[str, set[str]] = collections.defaultdict(set)
    for path in _source_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for name in _ENV_NAME.findall(text):
            if not envspec.is_declared(name):
                undeclared[name].add(str(path.relative_to(REPO)))

    assert not undeclared, (
        "\n\nEnvironment variables nobody declared:\n"
        + "\n".join(f"  {n}  ({', '.join(sorted(f))})" for n, f in sorted(undeclared.items()))
        + "\n\nAdd them to derate/core/backend/core/envspec.py -- name, default and the file "
        "that owns the read. If the name is a family rather than a variable "
        "(a per-provider key reference, a per-node address), add a DYNAMIC "
        "pattern instead.\n"
    )


def _python_env_defaults() -> dict[str, set[tuple[str, str]]]:
    """Every ``environ.get(<a derate name>, <default>)`` in the Python tree.

    Spelled that way on purpose: a literal example name in this docstring would
    be found by the scan above and reported as an undeclared variable.
    """
    found: dict[str, set[tuple[str, str]]] = collections.defaultdict(set)

    class Visitor(ast.NodeVisitor):
        def __init__(self, rel: str) -> None:
            self.rel = rel

        def visit_Call(self, node: ast.Call) -> None:
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in ("get", "getenv"):
                first = node.args[0] if node.args else None
                if (
                    isinstance(first, ast.Constant)
                    and isinstance(first.value, str)
                    and first.value.startswith("DERATE_")
                    and len(node.args) > 1
                ):
                    default = node.args[1]
                    text = (
                        default.value
                        if isinstance(default, ast.Constant) and isinstance(default.value, str)
                        else ast.unparse(default)
                    )
                    found[first.value].add((text, self.rel))
            self.generic_visit(node)

    for path in _source_files():
        if path.suffix != ".py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:  # pragma: no cover - a peer's file mid-edit
            continue
        Visitor(str(path.relative_to(REPO))).visit(tree)
    return found


def test_no_two_readers_of_a_variable_disagree_about_its_default():
    """Two defaults for one name is a silent behavioural fork.

    The image's old stand-in server (``docker/placeholder_app.py``, since
    deleted) defaulted ``DERATE_AGENT_PORT`` to whatever ``DERATE_PORT`` was
    while the Dockerfile and ``registry/config.py`` both said 8081, so an operator who named only the coordinator port got an agent
    on top of it and no error either way.
    """
    forks = {
        name: sites
        for name, sites in _python_env_defaults().items()
        if len({default for default, _ in sites}) > 1
    }
    assert not forks, "\n\n" + "\n".join(
        f"{name} is read with {len({d for d, _ in sites})} different defaults:\n"
        + "\n".join(f"    {default!r:24} {where}" for default, where in sorted(sites))
        for name, sites in sorted(forks.items())
    ) + "\n"


def test_declared_defaults_match_what_the_code_actually_falls_back_to():
    wrong = []
    for name, sites in sorted(_python_env_defaults().items()):
        var = envspec.VARIABLES.get(name)
        if var is None or var.default is None:
            continue
        for default, where in sorted(sites):
            if default != var.default:
                wrong.append((name, var.default, default, where))

    assert not wrong, (
        "\n\nderate/core/backend/core/envspec.py disagrees with the code:\n"
        + "\n".join(
            f"  {name}: declared {declared!r}, but {where} falls back to {actual!r}"
            for name, declared, actual, where in wrong
        )
        + "\n\nThe code is right and the declaration is the copy. Fix envspec.py.\n"
    )


# ---------------------------------------------------------------------------
# Dependency pins: requirements.txt is what the image installs (via the lock),
# pyproject.toml is what `pip install .` installs. Same list, or two builds.
# ---------------------------------------------------------------------------


def _requirement_lines(lines) -> set[str]:
    out = set()
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(re.sub(r"\s+", "", line).lower())
    return out


def test_login_lock_max_is_the_window_it_can_actually_reach():
    """A pair hold is measured from the last failure, and failures older than
    the window are pruned, so no hold outlasts LOGIN_LOCK_WINDOW_S; a larger
    LOGIN_LOCK_MAX_S (it was 3600) documents a hold that never happens."""
    from backend.contracts.auth import LOGIN_LOCK_MAX_S, LOGIN_LOCK_WINDOW_S

    assert LOGIN_LOCK_MAX_S == LOGIN_LOCK_WINDOW_S


def test_pyproject_pins_exactly_what_requirements_txt_pins():
    import tomllib

    reqs = _requirement_lines((REPO / "requirements.txt").read_text().splitlines())
    project = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]
    deps = _requirement_lines(project["dependencies"])
    assert reqs == deps, (
        "\n\nrequirements.txt and pyproject.toml disagree:\n"
        f"  only in requirements.txt: {sorted(reqs - deps)}\n"
        f"  only in pyproject.toml:   {sorted(deps - reqs)}\n"
    )


def test_requirements_lock_pins_every_requirement_with_hashes():
    """The image installs requirements.lock with --require-hashes; a pin bumped
    in requirements.txt and not recompiled would ship the old version."""
    from packaging.requirements import Requirement

    lock = (REPO / "requirements.lock").read_text()
    locked = {
        m.group(1).lower().replace("_", "-"): m.group(2)
        for m in re.finditer(r"^([A-Za-z0-9._-]+)(?:\[[^\]]*\])?==(\S+)", lock, re.M)
    }
    wrong = []
    for line in _requirement_lines((REPO / "requirements.txt").read_text().splitlines()):
        req = Requirement(line)
        name = req.name.lower().replace("_", "-")
        if name not in locked or not req.specifier.contains(locked[name]):
            wrong.append(f"{line} -> lock has {locked.get(name)!r}")
    assert not wrong, "\n\nrequirements.lock is stale; recompile it:\n  " + "\n  ".join(wrong)
    assert "--hash=sha256:" in lock


@pytest.mark.parametrize("doc", ["README.md", "docs/guide/install.md"])
def test_the_first_node_install_line_verifies_the_script_in_this_tree(doc):
    """The first-node line checks install.sh against a literal sha256.
    Edit install.sh and this fails until the docs carry the new hash."""
    import hashlib

    text = (REPO / doc).read_text()
    match = re.search(
        r'raw\.githubusercontent\.com/\S+/main/install\.sh[^`]*?echo "([0-9a-f]{64})  ', text
    )
    assert match, f"{doc}'s first-node install line no longer verifies a sha256"
    actual = hashlib.sha256((REPO / "install.sh").read_bytes()).hexdigest()
    assert match.group(1) == actual, f"{doc} pins {match.group(1)}, install.sh is {actual}"


def test_sparkrun_is_locked_and_the_image_has_one_pip_install():
    """sparkrun used to be a second, unlocked `pip install` after the
    hash-locked one, free to upgrade a locked package to suit its own ranges."""
    lock = (REPO / "requirements.lock").read_text()
    assert re.search(r"^sparkrun==\S+ \\$", lock, re.M), "sparkrun is not in requirements.lock"
    dockerfile = (REPO / "Dockerfile").read_text()
    installs = re.findall(r"\bpip install\b", dockerfile)
    assert len(installs) == 1, f"Dockerfile runs pip install {len(installs)} times"
    assert "--require-hashes" in dockerfile
