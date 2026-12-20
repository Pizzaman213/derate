"""The Claude Code hook that sends back a plan with no commit list."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / ".claude/hooks/plan_commits.py"


def run(payload) -> subprocess.CompletedProcess:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, str(HOOK)], input=text, capture_output=True, text=True)


def plan(text: str) -> dict:
    return {"tool_name": "ExitPlanMode", "tool_input": {"plan": text}}


@pytest.mark.parametrize("text", [
    "# Plan\n\n## Commits\n1. The default image\n2. The memory charge\n",
    "# Plan\n\n## Commits\n\n1. One small fix\n",
    "# Plan\n\n### Commits\n1) One small fix\n\n## Tests\n",
])
def test_a_plan_that_lists_its_commits_goes_through(text):
    result = run(plan(text))
    assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.parametrize("text", [
    "# Plan\n\n1. The default image\n2. The memory charge\n",
    "# Plan\n\n## Commits\n\nNo commits unless you ask.\n\n## Tests\n1. Run them\n",
    "# Plan\n\n```\n## Commits\n1. An example, not the list\n```\n",
    "",
])
def test_a_plan_without_the_list_is_sent_back_saying_what_to_add(text):
    result = run(plan(text))
    assert result.returncode == 2
    assert "## Commits" in result.stderr and "validation.md" in result.stderr


def test_the_plan_is_read_from_its_file_when_the_text_is_not_sent(tmp_path):
    path = tmp_path / "plan.md"
    path.write_text("## Commits\n1. One small fix\n")
    assert run({"tool_input": {"planFilePath": str(path)}}).returncode == 0


@pytest.mark.parametrize("payload", ["not json", "[]", {"tool_input": {}}])
def test_input_the_hook_cannot_read_never_traps_the_agent_but_says_so(payload):
    result = run(payload)
    assert result.returncode == 1  # shown to the user, and the plan still goes through
    assert "not checked" in result.stderr


def test_claude_code_runs_the_hook_when_a_plan_is_presented():
    settings = json.loads((ROOT / ".claude/settings.json").read_text())
    commands = [hook["command"] for entry in settings["hooks"]["PreToolUse"]
                if entry["matcher"] == "ExitPlanMode" for hook in entry["hooks"]]
    assert commands == ['python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/plan_commits.py"']
