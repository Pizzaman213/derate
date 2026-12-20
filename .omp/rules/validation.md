---
description: Every task ends with the validation gate and small local commits
alwaysApply: true
---
## Before you start: plan the commits

Every plan ends with a `## Commits` section: a numbered list, one line per commit, in the
order they land. The change that was asked for comes first; its side effects follow.

```
## Commits
1. Default image: vLLM f8d35134 on Sparks and x86, with its tests
2. Memory charge: count the pinned n-gram table
3. Refusal text: name the row that fits the machine
```

- Finish, test and commit one step before starting the next.
- Work that is not on the list is not in the task. If the task cannot work without it, add a
  line to the list and say so; otherwise report it and leave it alone.

## Before you finish

Before reporting ANY task done (anything beyond a one-line or docs-only change):

1. Run `cd .omp && npm run validate`. It is the mechanical gate; the step names it prints say
   what it checks (line budgets, generated-file staleness, typecheck and UI verifiers,
   native `<select>`, literal colours, inline SVG, missing tests, duplicate functions).
   Red means not done. UI verifiers run `--strict` and need `DERATE_CHECK_ADMIN_USER` /
   `DERATE_CHECK_ADMIN_PASSWORD`; `VALIDATE_LENIENT=1` is for a machine with no coordinator
   and must be said out loud in the report.
2. Commit on your own branch, so the edit can be read one piece at a time:
   - one commit per change a reader can judge alone (a behaviour with its tests, a refactor, a
     UI fix, docs). If the message needs "and also", it is two commits;
   - the first line says what changed, the body why. Name each file you stage, never a folder;
   - never on `dev` or `main`, and local only: pushing or opening a PR waits for the operator to ask.

Reviewer agents (`.omp/agents/`) are not part of finishing a task. Run one only when the operator asks.

Hooks hold this up, for every agent that plans or commits here:
- `.claude/hooks/plan_commits.py` sends back a Claude Code plan with no `## Commits` list;
- `.githooks/commit-msg` refuses a commit of more than 10 code files (tests, docs and data are
  not counted). A change that really is that wide says why on a `One-change: <reason>` line;
- `.githooks/pre-push` runs step 1.

The git hooks need `git config core.hooksPath .githooks` once per clone.

## Every agent, not only the main one

This applies to every agent that edits files: the main session, `task`, `sonic`, `icon-smith`
and anything a task spawns. Before such an agent returns to its caller with "done":

- run `cd .omp && npm run validate -- --fast` (the full run when the work touched Python,
  contracts or the UI build) and paste the PASS/FAIL lines into its result;
- never report done on a red gate: fix it, or return the red lines as the result and say
  what is blocking;
- an agent that only reads (`scout`, `reviewer`, `design-reviewer`, `security-reviewer`,
  `duplication-reviewer`, `repo-steward`, `breaker`) is exempt, because it has no change to
  validate. `security-reviewer` and `reviewer` are omp built-ins and have no file in `.omp/agents/`.

The agent that started the work makes the commits; subagents do not.
