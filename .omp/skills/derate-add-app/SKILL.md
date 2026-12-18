---
name: derate-add-app
description: Use when adding an app to derate's Apps catalog (a new derate/apps/<id>/ folder), updating one to a newer image, judging whether a product such as an agent, chat UI or workflow tool can be a derate app at all, or when an app installs but does not chat, loses its data or login, or stops after a key renewal.
---

# Adding an app

**The goal.** The operator presses Install, and gets what the card says, working
on this cluster's models, still working after derate renews its key. An app is
a folder of data: if you are editing Python or the UI, stop, because that is a
different task.

Read first, because this file does not repeat them:

- `derate/apps/README.md`: every key of `app.yaml`, the pictures, the CLI, and
  "What derate does to your container".
- `derate/apps/hermes/` (configured by files) and `derate/apps/open-webui/`
  (configured by environment). Copy the nearer one's habits.

## 1. Is it an app?

Answer from the publisher's own docs, repository and registry, and keep the URLs.

| Question | How to answer it |
|---|---|
| Is there a published image, pinned, for arm64? | `docker manifest inspect <image>:<tag>` |
| Does that one container do the job alone? | Read the install guide. A CLI that calls Docker, a compose file with a database, or a Docker socket means no. |
| Does it have a web page, on a port you can choose? | Its docs, then step 2. |
| Can it use an OpenAI-compatible server, by variable or by file? | Find the exact names for base URL, key and model. |
| Does it do without a GPU, a host folder, a device and extra rights? | derate refuses all of them. |
| May derate ship its icon? | The licence of the icon itself. If not, draw a plain one. |

Then exactly one of these is true:

- **All yes.** Go on.
- **The product is more than the container** (an installer, a sandbox, several
  services), but a published image of its main part runs alone. Go on, and
  name the app after **what runs**: `id`, `title` and `blurb` name that part,
  and the product goes in `tags` and the README. The README's first section
  says what is missing and where to get the whole product. Tell the operator
  first thing in your report that this is not the product they named.
- **Nothing published runs alone.** Stop. Write no folder. Report which answer
  was no, with its URL, and what would have to change.

In the middle case use the image the named product publishes, because that is
what the operator asked for. `version.tested` is the version of what runs, not
of the product, because the card shows it beside the title.

## 2. Run the image by hand

Before writing `app.yaml`, run the image the way derate does: its own
confinement flags, a throwaway volume, and each config file copied in by name
(copying a folder would change the owner of the volume's root, which derate
does not do). A made-up key is enough here.

```bash
H=$(PYTHONPATH=derate/core python3 -c 'from backend.serving.apps.docker import HARDENING; print(*HARDENING)')
docker create --name try-<id> --network host $H -v try-<id>:/data -e NAME=value <image> <command>
docker cp config.yaml try-<id>:/data/config.yaml
docker start try-<id>
docker rm -f try-<id>; docker volume rm try-<id>     # before step 5: it holds the port
```

Write down:

- `docker image inspect`: its user, entrypoint, command, declared volumes.
- The port it listens on, and the setting that moves it. Pick a port free in
  `ss -ltn` and in every `derate/apps/*/app.yaml`; never 8080 or a product's
  famous default, which the operator may already run.
- Every path it writes: `docker diff try-<id>`. Is all of it that matters under
  one folder, secret-signing keys included?
- Which page answers only once it is really ready. That is `ready`.
- Is the login read on every start, or only the first (`login.reset`)?
- Does it save the key or the URL in its own database? Find the setting that
  stops that.
- What does its own installer or setup wizard set? Run it in a throwaway
  container with the defaults accepted, and compare the config it writes with
  yours. The operator never runs that wizard, so whatever it turns on has to be
  in your files, and what needs an account goes in the README as left to them.

## 3. A bed with a real model

Use the `derate-testbed` skill's script. Its coordinator mounts this checkout,
your folder included. Use your own name and a free 18xxx port.

```bash
export TESTBED_NAME=derate-tb-app-<id> TESTBED_PORT=18640
T=.omp/skills/derate-testbed/testbed.sh
bash $T up
bash $T launch '{"model_id":"Qwen/Qwen3-4B-Instruct-2507","context":65536,"concurrency":1,"engine_options":{"tool_call_parser":"hermes"}}'
bash $T chat Qwen3-4B-Instruct-2507
```

That model calls tools reliably. On 2026-12-17 it was charged 22.7 GiB and took
4 minutes; `testbed.sh plan` with the same JSON says what it is charged today.
Leave 10 GiB free beyond that. With less memory, `Qwen/Qwen3.5-2B` with the
`qwen3_coder` parser (11.2 GiB) is enough for chats, but it often writes a tool
call out as text, which is the model failing and not the app. With less still,
wait. Never put a proxy in between that says a model has tools or context it was
not launched with.

Change apps only through `try-app.sh`, never on the bed's Apps screen: the bed
also lists the live coordinator's apps, and its buttons act on the real ones. To
try an app that is already installed live, copy its folder to
`derate/apps/<id>-try/` with that id and another port, and delete the copy
before step 7.

## 4. Write the folder

`PYTHONPATH=derate/core python3 -m backend.serving.apps new <id> --title "..."`,
then `render` and `check --image` until clean. A comment in `app.yaml` says why
each value that is not obvious is what it is, with what happened without it.

`needs` is measured. For `min_context`, divide `used`'s tokens in by its
requests to see what the app sends before any chat, then lower the app's own
context context setting until a two-step task fails. Claim the last value that worked, or
a higher one with the reason in a comment. For `tools`, see what a chat does on a model launched without a parser.

Leave the app's own protections on. A setting its publisher calls dangerous or
insecure goes in only when the page cannot be opened without it and no narrower
setting works (one allowed address instead of all), and then it is listed in
the report. Its page is open to the whole LAN, so turn on its login rate limit
if it has one.

## 5. Prove it

```bash
A=.omp/skills/derate-add-app/try-app.sh
bash $A install <id>
bash $A password <id>      # for your own script; never in a report or a picture
bash $A fits <id>          # every served model, and the card's sentence for each
bash $A used <id>          # 2-3 minutes behind
bash $A recreate <id>      # what derate does every month, timed
bash $A reset <id>         # a new password, when the login is read every start
```

Leave it installed until step 7; the pictures need it.

| Claim | What shows it |
|---|---|
| It answers through derate | A chat typed **in the app's own page** gets a reply, and `used` shows tokens out. A 200 from the page shows nothing. |
| It can do its job | For an agent, tool calls whose effect you check yourself (a file in the container, a command's real output), in three new chats. Not one long chat: a model repeats its own earlier mistake. |
| The operator can sign in | With the generated password, at `localhost`, `127.0.0.1`, the machine's name and its LAN address. The Open button goes to one the operator is not on, so each of them is used. |
| It survives a renewal | `recreate`, then: the old chat is still there, the login still works, and a **new** chat gets a reply. A time over 60 seconds goes in the report. |
| The password can be reset | `reset`: the old one is refused and the new one works. Otherwise `login.reset` is false. |
| The wrong model is refused | `fits` prints the sentence, once for each part of `needs`. Context is judged first, so `tools` needs a model with enough context and no parser (`Qwen/Qwen3-0.6B` reaches 40,960), and `min_context` one below it. |
| It cleans up | In step 7, `remove` says `nothing left`. |

A row you did not run is reported as not proved.

On the machine itself its own name is a loopback address, so an app that
treats `localhost` as trusted looks easier to open than it is. Start Chromium
with `--host-resolver-rules=MAP <name> <LAN address>` to see what a second
machine sees.

## 6. Pictures

A worktree's `node_modules` is a link that can lead to an empty folder, and it
may not be removed. When it is empty, work from a copy:

```bash
rsync -a --exclude node_modules --exclude dist derate/core/frontend/ <scratchpad>/frontend/
(cd <scratchpad>/frontend && npm ci)
node <scratchpad>/frontend/scripts/app-shots.mjs --url http://127.0.0.1:<port>/ --out derate/apps/<id>/screenshots
```

`app-shots.mjs` captures a page, not a conversation, and gives up on a page
that never goes quiet. For a chat, put a short Playwright script beside it in
the copy, with the same browser (`src/check/browser.mjs`). Playwright prints
what it typed when a step fails, so type the password in a `try` that does not
print the error.

Open every picture: one shows a reply from a model the bed served, and none
shows a key or a password.

## Updating an app

Install the **old** version on the bed and chat in it. Then change `image` and
`version`, and run `recreate`: that is how the new version reaches people who
have the app, on their old volume. Repeat the renewal row of step 5. A changed
template without `{{api_key}}` does not reach them, so a change that needs one
(a new port, a renamed setting) breaks existing installs: say so in the
CHANGELOG, with what to do.

## 7. Finish

`check <id> --image`, `python3 -m pytest -q tests/unit/test_apps_catalog.py`,
the gate and reviewers in `.omp/rules/validation.md`. Then, also when you stop
early or something failed, `bash $A remove <id>` and only after it `bash $T
down`: an app left behind keeps running with no derate that owns it.

A subagent that cannot start reviewers says so in the report.

Report in this order:

1. **What installs**, in one sentence, and what is missing if it is not the
   whole product.
2. **For the operator to decide**: every protection turned off and what breaks
   with it on, every default you changed, anything about the licence or icon.
3. The table from step 5, each row with its evidence or "not proved".
4. What you started, and that it is gone.
5. Anything here or in the README that was wrong or missing. Fix it there too.
