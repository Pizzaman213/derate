"""The git hook that refuses one commit covering too many code files."""
import os
import subprocess
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[2] / ".githooks"


@pytest.fixture
def git(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    for who in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{who}_NAME": "t", f"GIT_{who}_EMAIL": "t@example.invalid"}

    def run(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, env=env, capture_output=True, text=True)

    run("init", "-q", "-b", "main")
    run("config", "core.hooksPath", str(HOOKS))
    assert run("commit", "-q", "--allow-empty", "-m", "start").returncode == 0
    run.root = tmp_path
    return run


def stage(git, *names):
    for name in names:
        path = git.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    git("add", "-A")


def code(count, folder="src"):
    return [f"{folder}/file {n}.py" for n in range(count)]


def test_ten_code_files_are_one_commit(git):
    stage(git, *code(10))
    assert git("commit", "-m", "One change").returncode == 0


def test_eleven_are_refused_and_the_message_says_how_to_go_on(git):
    stage(git, *code(11))
    result = git("commit", "-m", "Everything at once")
    assert result.returncode != 0
    assert "11 code files" in result.stderr
    assert "git reset" in result.stderr and "One-change:" in result.stderr
    assert git("rev-list", "--count", "HEAD").stdout.strip() == "1"


def test_tests_docs_and_data_do_not_count(git):
    stage(git, *code(10), *code(20, "tests/unit"), *[f"docs/{n}.md" for n in range(20)],
          *[f"data/{n}.json" for n in range(20)], *[f"ui/{n}.check.mjs" for n in range(5)])
    assert git("commit", "-m", "One change with its tests").returncode == 0


def test_a_wide_change_goes_through_with_its_reason(git):
    stage(git, *code(30))
    assert git("commit", "-m", "Rename a module", "-m", "One-change: a rename touches every import").returncode == 0


def test_an_empty_reason_is_no_reason(git):
    stage(git, *code(30))
    assert git("commit", "-m", "Rename a module", "-m", "One-change:").returncode != 0


def test_a_merge_is_not_judged(git):
    git("checkout", "-q", "-b", "side")
    for part in range(3):
        stage(git, *code(10, f"part{part}"))
        assert git("commit", "-m", f"Part {part}").returncode == 0
    git("checkout", "-q", "main")
    stage(git, "other.py")
    git("commit", "-m", "Other")
    assert git("merge", "--no-ff", "-m", "Merge side", "side").returncode == 0
