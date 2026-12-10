---
description: Where a Python module goes under derate/core/backend/, and why the tree is grouped by domain
alwaysApply: true
---
`derate/core/backend/` is five domain folders, the frozen `contracts/`, and `node.py`. Nothing else
sits at its root.

`derate/core/` is the **source root**, not a package: the package is `backend`
(`from backend.cluster import alerts`), and `core/` holds it beside `frontend/` (the UI).
`derate/apps/` -- software that runs against the API -- goes beside `core/` inside `derate/`,
talks to derate over `/v1`, and is never imported by `backend`.

| Folder | Put a module here when it is about |
|---|---|
| `backend/core/` | a stdlib-only leaf that any package may import and that imports none of them back. Not the `core/` source root one level up: that one holds only `backend/` and `frontend/` |
| `cluster/` | the machines and the wire |
| `models/` | what to run and how, and the measurements behind it (`bench/`) |
| `access/` | who may call, and the record of it |
| `serving/` | the HTTP surface and the upstreams it routes to |

What each folder holds today is listed once, in `derate/core/backend/README.md`'s
"The whole repository, annotated" section (`CLAUDE.md` keeps a one-line-per-folder summary).

**Why.** Until 2026-11-30 the root held 17 packages and 19 loose modules side by side
(`alerts.py` next to `paths.py` next to `head_scan.py`), so a search could not be narrowed
by folder and nothing said where a new module belonged. The regroup made the folder answer
"what is this for", and cut the root to six folders and `node.py`.

Rules that keep it that way:

1. **No new module at the `derate/core/backend/` root, and no new top-level folder.** Pick the
   domain. A module that fits none of them is a question to raise, not a sixth folder.
2. **A filename that is unique today stays unique.** `keys_api.py`, `settings_store.py`
   and the rest are findable by name alone. Generic names that already repeat
   (`service.py`, `config.py`) are fine inside their own package.
3. **A move is `git mv` plus import rewrites, with no shim left at the old path.** A
   re-export stub doubles every name in a search, which is the thing the grouping removed.
   Same method as the `providers/` regroup (PR #43).
4. **Cross-domain imports are absolute** (`from backend.core import paths`), never
   `from .. import`: a relative import that leaves its package breaks the next time either
   side moves. Relative imports inside one package are fine.
5. **Code that finds files relative to `__file__` counts levels** (`parents[5]` from
   `serving/gateway/` is the repo root, `parents[3]` is `derate/core/`, the source root). Moving a module deeper breaks those silently;
   grep `__file__` in anything you move.
6. **After a move**, regenerate the contracts (`manifest`, `routes`, `document --write`),
   update the annotated tree in `derate/core/backend/README.md` and `CLAUDE.md`'s Layout summary, and grep the old
   dotted path, the old slash path and the escaped `core\/backend\/...` form in `.omp/scripts`
   regexes -- all three exist in this repo. A path segment spelled as a Python string
   (`/ "core" / "backend" /`) is a fourth, and a `../`-relative import or link from either
   side of the move is a fifth.
7. **A module name another artifact runs is an interface, not a path.** The tts image runs
   `python3 -m control_plane.runtimes.tts` and every image already built on a Spark answers
   to that name, so the regroup moved the source to `models/runtimes/` and left the image's
   name alone (`docker/tts.Dockerfile` copies it back to the old place). Before moving
   anything, grep for it in `docker/`, rendered command templates and `adopt.py` markers.
   The unit suite checks rendered text, not a container, so it cannot catch this.
