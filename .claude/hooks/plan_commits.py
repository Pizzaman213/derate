"""Claude Code PreToolUse hook on ExitPlanMode: a plan must list its commits.

Exit 2 sends the plan back with the reason. Input this cannot read exits 1, which
Claude Code shows the user without stopping the agent. See .omp/rules/validation.md.
"""
import json
import re
import sys
from pathlib import Path

REASON = """This plan does not list its commits. End it with a section like this, then present it again:

## Commits
1. <the change that was asked for, with its tests>
2. <a side effect it needs>

One line per commit, in the order they land; a one-step plan has one line.
Commit each step before starting the next (.omp/rules/validation.md)."""


def lists_commits(plan: str) -> bool:
    prose = re.sub(r"^```.*?^```", "", plan, flags=re.M | re.S)
    section = re.search(r"^#{1,6} +Commits\b.*?$(.*?)(?=^#{1,6} |\Z)", prose, flags=re.M | re.S | re.I)
    return bool(section and re.search(r"^\s*\d+[.)] +\S", section[1], flags=re.M))


def main() -> int:
    try:
        sent = json.load(sys.stdin)["tool_input"]
        plan = sent["plan"] if "plan" in sent else Path(sent["planFilePath"]).read_text()
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(f"The plan's commit list was not checked: {error!r}", file=sys.stderr)
        return 1
    if lists_commits(plan):
        return 0
    print(REASON, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
