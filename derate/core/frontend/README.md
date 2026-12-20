# UI

Agent H. Owns `derate/core/frontend/**` and nothing else. Reads everything over Agent G's HTTP
surface as specified in `00-architecture.md` §4.8, and calls no other component
directly.

```bash
npm install
npm run dev        # http://localhost:5173, proxies /api and /v1 to :8080
npm run build      # static assets into dist/, served by the coordinator
npm run typecheck
npm run check      # the *.check.mjs suite -- this UI has no other test runner
npm run screens    # derate/core/frontend/screens/<dest>.png, one per destination, no assertions
```

`npm run check` discovers the verifiers rather than listing them, and reads what
each one needs off its `// requires:` line -- a live coordinator, python, a
browser, captured fixtures, or nothing. **An unmet requirement is a SKIP, named
in its own column, never a pass**; `npm run check -- --strict` makes each skip a
failure, which is what to use on a box where the coordinator is actually up.
`src/check/harness.mjs` is the prelude a new verifier starts from. Individual
files still run on their own -- `node src/state/router.check.mjs` -- and that is
still the inner loop.

`npm run screens` opens a browser, as `src/shell/phone.check.mjs` does for a
phone (390 and 360px, with touch; PNGs in `screens/phone/`). It drives the Chromium
already in the Playwright cache (nothing is downloaded) over every destination
in `state/routes.ts` and leaves a PNG per screen in `derate/core/frontend/screens/`, which is how
you see what a change actually did rather than inferring it from the source.

## Running before there is a cluster

The client is **live only**. `src/api/fixtures.ts` and `VITE_API_MODE` are gone
as of the derate port: the coordinator is always there in the deployed shape,
and a second code path that only runs when it is not was a second thing to keep
honest.

The day-0 stub still exists, on the server side, and is the way to bring up a
richer cluster than the machine in front of you:

```bash
DERATE_GATEWAY=http://localhost:8088 npm run dev   # against a real coordinator
```

`vite.config.ts` proxies `/api` and `/v1` to `$DERATE_GATEWAY`, defaulting
to `:8080`. Point it wherever the coordinator actually is.

The cluster wiring editor's rules -- the socket table, the document's ops, the
particle emission -- are checked without a browser or a cluster:

```bash
node src/tabs/cluster/sockets.check.mjs   # what can connect, and every refusal sentence
node src/tabs/cluster/doc.check.mjs       # edits -> /api/wiring ops, against tests/fixtures/wiring_rules.json
node src/tabs/cluster/particles.check.mjs # what gets drawn, in and out
```

The URL scheme has one too, for the reason under **URLs** below -- a URL is the
only part of this UI that leaves the machine, so both directions of it are
checked:

```bash
node src/state/router.check.mjs
```

The history adapters have their own verifier, for a different reason: one route
answers with raw per-second columns under six hours and bucket aggregates
beyond, and reading the wrong shape yields an empty chart rather than an error.
Typecheck cannot catch it — every column is optional precisely so both shapes
fit one type. It runs against real payloads captured from a live coordinator,
because a fixture written from the same reading of the schema that produced the
bug agrees with the bug:

```bash
# from the ui root, with a coordinator reachable and a node that has samples
C=http://localhost:8088 N=spark-01 FX=/tmp/derate-history-fx
mkdir -p $FX
curl -s "$C/api/history/nodes?node_id=$N&from=-5m"    > $FX/nodes-raw.json
curl -s "$C/api/history/nodes?node_id=$N&from=-24h"   > $FX/nodes-1m.json
curl -s "$C/api/history/requests?from=-6h&limit=500"  > $FX/requests-raw.json
curl -s "$C/api/history/requests?from=-7d&limit=500"  > $FX/requests-1m.json
HISTORY_FIXTURES=$FX node src/state/history.check.mjs
```

It asserts the fixtures really are the two shapes it thinks they are, so a
schema change fails the check rather than quietly passing it.

The Ollama target has one because the string it builds is the whole feature —
`hf.co/<repo>:<publisher tag>` is what a remote daemon resolves against a
HuggingFace manifest, and a green typecheck says nothing about whether the tag
is spelled the way the repository spells it:

```bash
node src/tabs/models/ollamaTarget.check.mjs
```

It also pins the ladder partition, whose two branches are near enough inverses
that a mix-up would look plausible: under the cluster runtimes the servable
rows are what the gateway marked `launchable`, and under ollama they are the
GGUF rows, which are exactly the ones it did not.

The sidebar's Activity rows have one because every rule in them is a way of
declining to print a number, and every one of those compiles perfectly:

```bash
node src/sidebar/activity.check.mjs
```

A download with no reported total yet gets `value: null`, not `0` — the two are
different pictures (`ProportionBar` draws null as a dashed empty track and zero
as a solid one), and a solid 0% bar states that a transfer nothing has measured
is 0% done. A launching model gets `null` for almost all of a launch, and a
real fraction for one step of it: the server reads the backend's own log
(`/api/activity` carries `phase`, `status` and `fraction`), and the checkpoint
loader counts its own shards — "5/11" is a measurement somebody else made. The
image pull, the download, the compile and the graph capture all still report
`null`, because nothing reports a denominator for any of them, and a bar
filling at an invented rate is the thing this project refuses to ship.

The phase vocabulary is the server's (`derate/core/backend/models/deploy/progress.py`); the
words on screen are `src/state/launchPhase.ts`, which the rail and the setup
wizard share so they cannot drift into two ladders again.

## The Runtime picker chooses between two verbs

`vllm` and `sglang` mean plan → fit gate → the launcher, onto machines this cluster
owns and measures. `ollama (CPU)` means telling a provider — a box on the LAN
that derate does not orchestrate — to fetch a GGUF onto itself. The gateway
then routes to it like any other remote target.

Almost everything that differs on screen follows from that one distinction
rather than from the runtime's name, and `state/runtime.ts` states it once as
`servesOnCluster()` so no call site re-derives it:

- **No plan call.** `POST /api/plan` answers "does this fit on a machine in
  this cluster", and under a provider runtime no machine here carries it.
- **No node board and no degrees.** A provider picker takes their place;
  there is one box and nothing to split across.
- **Every fit field is suppressed, not reused.** The verdict lamp goes hollow
  and the Headroom and Decode columns are dropped. `_variant_verdicts` filters
  to profiles with addressable GPU memory *before* it walks, so those figures
  do not merely omit the provider's box — they describe a different machine.
  Predicted decode from a node's memory bandwidth would be wrong by orders of
  magnitude on a CPU, printed as a bare number with nothing qualifying it.
- **The fit gate's sentence is withheld.** It renders through `Verbatim`
  everywhere else because it names the numbers the gate used; that promise is
  exactly what makes it wrong to show beside a button that starts something on
  a machine the gate never looked at.
- **`?on=`, `?tp=`, `?pp=` and `?ep=` are left alone**, not cleared. They are not in
  this runtime's request, but discarding a machine selection because somebody
  glanced at another runtime would lose it on a reload with nothing launched.

The runtime itself is deliberately *not* in the URL. `?ctx=`/`?seq=`/`?on=` are
there because a verdict is only worth sending to somebody if the question it
answers travels with it — and under this runtime there is no verdict to send.

`?on=` reaches the fit gate now, not just the launch. `GET /api/models/variants`
and `GET /api/capacity` both take it, so the quantization ladder is sized on the
machines the board has ticked, at the widest tensor-parallel degree the *model*
legally admits over them. The pane used to apologise for that gap in prose —
"Each row is sized on a single machine, so it does not account for the N you
ticked above" — which was honest and useless: the numbers were still the wrong
ones, and the sentence only appeared when the operator had ticked the machines
rather than when the planner chose them. The response carries `sized_on`, and
the caption states it.

## URLs

Every screen has one, and so does most of what you can select on it. The rule
for which half of a URL a thing goes in:

```
the PATH names the screen         /dashboard  /models  /cluster
                                  /chat  /apps  /usage  /settings
...and the screen's own subject   /models/meta-llama/Llama-3.1-8B
                                  /usage/requests/<id>  /usage/keys/<id>
                                  (/usage's panes -- overview, requests, rate-limits, keys --
                                  is a path segment, Route.sub; the old /spend,
                                  /keys, /requests paths are parse-only aliases)
                                  /settings/<section>  (connection, nodes, instance,
                                  storage, ...: Route.section, always spelled out;
                                  a bare /settings opens instance with ?node=,
                                  connection without)
the QUERY names what is selected  ?node=spark-01        a machine
                                  ?link=spark-01~spark-02   a link
                                  ?dep=qwen3-30b-a3b    the deployment in the sidebar
                                  ?open=node:spark-01   the sheet, over any screen
                                  ?open=app:hermes      an app's sheet: its controls,
                                                        logs and its key's usage
                                  ?ctx=32768&seq=4      an override of what the fit
                                                        verdicts are taken at; absent
                                                        means the coordinator picks
                                  ?on=spark-01,spark-02 the machines they are taken on
                                  ?tp=1&pp=1&ep=2       the degrees, as a set: all three
                                                        or none. No ?dp= -- placement.ts
                                                        pairs it to ?ep=
                                  ?q=task:vision%20qwen what the models list is
                                                        narrowed to, as typed in its
                                                        bar; kept when a model opens,
                                                        written with replace so typing
                                                        is not a trail of Back steps
                                  ?win=7d               a usage pane's window
                                                        (overview: 24h, 7d, 30d, absent
                                                        is all; requests: 24h, 7d, 30d,
                                                        absent is 24h; rate-limits: the
                                                        same windows, absent is 30d)
```

`/usage?dep=<served model or deployment id>` opens the Rate limits pane for
that subject, canonicalized to `/usage/rate-limits?dep=…`. Its current model
state is separate from the durable 429 log. `?provider=` and `?target=` narrow
history; Requests accepts them too, with `?status=429` for rate-limit failures.
Request detail preserves the recorded upstream message and retry delay when
they were captured; older rows are not retroactively inferred.

Selections are query parameters rather than path segments because they are not
owned by a destination: the same machine is selectable on the cluster editor, in
the dashboard's telemetry strip and in the sidebar roster, and the sheet is a
modal that sits over whichever screen is showing. A model id is a path, because
it is the subject of the screen and because `/models/meta-llama/Llama-3.1-8B`
is the URL somebody would guess.

**Speculative decoding is not in the URL.** It was `?spec=method:k&head=<repo>`,
and because every navigation merges into the current URL, one model's draft head
rode along onto the next model opened. A head is trained for one target, so the
choice is the model session's state, saved with profiles and relaunches. An old
link that still carries `?spec=` or `?head=` drops them on canonicalisation.

**There is no `?dp=`, and that is the one place this scheme pairs two things.**
vLLM builds no rank group for expert parallel -- `--enable-expert-parallel` is a
boolean, so the expert-parallel size IS `dp * tp` -- and the shape the planner
emits across machines is `dp = ep` with `tp = 1`. A data-parallel box would
therefore have exactly one legal value given EP and no meaning without it, so
`state/placement.ts` writes the pairing into the request and the field stays a
single EP. It is not a legality check in the browser, which `DegreeFields` is
careful not to do: `legality.py::ep_rejection` still judges the pairing and
still refuses a bad one in its own words. EP has a field at all because the
planner can never pick it on this hardware -- `EP_VIABLE_THRESHOLD` is 40 GB/s
and a Spark tops out at 23.15 -- so the operator's is the only expert-parallel
plan that will ever run here.

The method is deliberately NOT validated against the union the API declares. A
URL is somebody else's text, and which methods a checkpoint offers is the
coordinator's answer -- it gives it as a sentence naming what this model does
support. Dropping an unknown method in the parser would turn a shared link into
a silently different launch. The drafted-token count IS validated, because an
unreadable count has no honest reading at all: there is no server-side answer to
"draft NaN tokens".

**`?dep=` carries a served name, never a deployment id.** `state/selection.tsx`
matches it against `served_name`, so a `deployment_id` there does not fail
loudly -- it matches nothing, falls through to `defaultDep()`, and silently
selects somebody else's deployment. That is worse than a 404, because the
screen looks like it worked. `POST /api/deployments` returns a `DeploymentDTO`
carrying both, and `useModelSession`'s `serve()` navigates with `dep.served_name` for
exactly this reason.

`state/routes.ts` is the scheme -- `parse` and `href`, pure, no React.
`state/router.tsx` is the provider, the `useRouter` hook, and the push/replace
policy. `state/selection.tsx` reads and writes the four selections through it;
every caller still just says `selectNode(id)` and does not know a URL was
involved.

**Selecting replaces, opening pushes.** Clicking across the cluster editor is
scrubbing, not navigating, and a history entry per click would make Back a
hundred-press undo of something nobody thinks of as an action -- the URL still
updates, so it is still shareable. Opening the sheet or a model's detail pane
pushes, because those are screens and Back is how people close screens. Closing
either one replaces, so Back from a closed sheet goes where you were before you
opened it rather than reopening it. A dialog has no URL, but on a phone it is a
screen too, so there Back closes it (`state/useBackCloses.ts`).

**A URL has one spelling.** A model id on a destination that has no models on
it is never written: it would be a second URL for one screen, and two spellings
of a shared link is how you end up unable to tell whether two people are
looking at the same thing.

**`?ctx=` and `?seq=` are overrides, and absence is not the default.** This
reversed on 2026-09-07. `?ctx=8192` used to be normalised away, because absence
and 8192 were the same request. They are not any more: no `?ctx=` means the
coordinator picks a context *per model* — the largest that fits at the best
quantization that holds it, capped at the model's own `max_position_embeddings`
— and that is the default path for the whole models screen. `?ctx=8192` means
somebody overrode that and every verdict is taken at 8192.

Two questions, so two URLs; the rule above is intact, because there is still
one spelling per meaning. Dropping an explicit 8192 on the way out would
silently rewrite an override into "you choose" on a link somebody shared, which
is the same failure the old normalisation existed to prevent, pointed the other
way. `router.check.mjs` asserts both directions and says so.

Nothing on the models screen writes these any more except the Serve panel's
**Advanced** disclosure, which is also the only way back — a "Choose for me"
button, because once a number is in the URL there is no value you can type that
means "you pick", and clearing the box types 0.

**The coordinator has to answer a deep path with `index.html`.** Nothing exists
on disk under `/models/meta-llama/Llama-3.1-8B`; the router in the page reads
the path itself. `_UIStatics.get_response` in `derate/core/backend/serving/gateway/app.py`
does that, and deliberately does *not* do it for `/api`, `/v1` or a missing
hashed asset. Break that and the links work exactly once -- for the person who
never reloads. Vite's dev server does the same by default.

## Layout

```
src/api/        types mirrored from the frozen contracts, the HTTP client,
                and a defensive credential scrub
src/state/      polled resources, the 1 Hz metrics stream, the URL scheme
                (routes.ts, router.tsx) and selection
src/styles/     the token layer; dark mode redefines five variables
src/components/ Readout, Lamp, Bars, Panel, Verbatim
src/shell/      header, app shell, the one sheet
src/sidebar/    roster, plan, routing, cost
src/tabs/       dashboard, cluster, spend, settings
src/inspectors/ deployment detail — two columns, the backend log filling the
                right one — and node/ — the node page: charts, what it serves,
                requests that ran on it, its links, events and logs, and a
                terminal
```

**Two dependencies beyond React and the fonts: `@xterm/xterm` and `uplot`.**
xterm is not in the bundle at all — `Terminal.tsx` reaches it through a dynamic
import, so Vite emits it as its own chunk and its 84 kB is fetched the first
time somebody opens a shell and never otherwise. A VT100 emulator that fits in
a few hundred lines renders `top` and `vim` wrong, so there was nothing to
weigh.

uPlot is the harder call, because the rule it looks like it breaks — *"do not
add a chart library for one line graph"* — is a real rule and `Chart.tsx` did
build its SVG paths by hand for exactly that reason. What changed is that the
charts stopped being one line graph. The durable archive gave every window a
rolled form carrying a bucket average AND a bucket maximum, which one path
cannot draw; four charts of one machine are read against each other and so need
one shared cursor; and a window can now report the stretches it knows it is
missing, which want to be geometry rather than a paragraph. Forty-five
kilobytes of canvas for three features that were each a rewrite of the renderer
is the trade the rule is asking about, not a framework imported to avoid thirty
lines.

It is also the only charting library whose data model was already this one's:
`spanGaps` defaults to **false**, so a null lifts the pen without being asked.
Recharts interpolates across nulls by default, which is the single thing this
product refuses to do — see `chart.ts`, where that promise is pinned at the
boundary rather than left to a third party's default, and `chart.check.mjs`,
which fails if it ever stops holding. The 24px spark cell in the deployments
strip is still hand-drawn SVG: no axis, no cursor, no band, and one per table
row.

## Things that look like details and are not

**Tabular figures.** Every number updates once a second. `Readout` reserves its
width in `ch` and formats to a fixed decimal count, so a value crossing from two
digits to three moves the digits and never the unit. Verified: over twelve
samples the hero cycled through nine values with its left edge, box width and
the caption below it all fixed to the pixel.

**A chat turn is coloured by which model it went to.** The picker can move
between sends, so a transcript is not necessarily a conversation with one
model, and until `tabs/chat/tags.ts` the only thing that said so was the name
over each *answer* — a question carried no destination at all. Each block now
takes a rule, a 6% tint and a label colour from the model it went to, assigned
by **order of first appearance and not by hashing the name**: a hash is stable
across transcripts and can still hand two models in the *same* transcript one
colour, which is the only thing the mark must never do. Four hues, each also
used dashed, gives eight identities; a ninth model is drawn plainly rather than
repeating one, because an absent mark says "read the name" and a wrong mark
says "these are the same model".

The colour is never the only mark — every block spells its model out, and a
user turn now reads `you → <model>`. The hues are held apart by
`tags.check.mjs`: at least 40° between any two, and at least 40° from
`--live`/`--warn`/`--fault`, so a model can never be read as a verdict on
itself. That threshold is not decoration. The first version of this shipped
blue against teal, 29° apart, on the two commonest slots: every assertion
passed, both models were correctly coloured, and nobody could tell at a glance
— which was the entire feature. The screenshot caught it and the number is now
in the verifier.

**`Verbatim` exists to make a rule structural.** Planner and fit strings are
more precise than any rewrite, and they are the product. They are rendered
exactly as received — never truncated, re-cased, or summarised. Rendering one
through anything else is the bug.

**The cluster screen is a wiring editor, and it draws every machine.** One
block per node in `/api/topology`, whether or not it is running anything — an
idle Spark, a node that just joined and a node that has gone unreachable are
all things you need to see. Requests read left to right: API Input, rate
limits, one load balancer split per served name, machines and providers,
the matching merge, API Output. Only the wires the server will accept are
editable (a cloud wire to a provider model, a rate limit into a split, a draft
model's `deploy to`), and an edit is a `POST /api/wiring` op, dry-run before
Save. The rules, the document and the React Flow pitfalls are in
`src/tabs/cluster/README.md`.

**Positions are dealt, then the operator's.** Blocks are dealt into fixed
columns deterministically, so nothing moves between refreshes; a dragged block
stays where it was dropped, saved per cluster in localStorage, and `Reset
layout` appears only once there is something to put back.

**The unmeasured mesh is not all drawn at once.** `/api/topology` returns every
pair, so twelve machines is sixty-six edges of which one or two carry a figure.
A machine-to-machine line is drawn when it is measured, when a deployment spans
the pair, or when there are four machines or fewer. The Links card lists all of
them either way.

**And `/chat` is the screen that makes a speech model reachable.** The
gateway has served `POST /v1/audio/speech` since the audio work landed,
and for a while nothing in the product could send one: the chat picker filtered
audio models out, which left a runtime this repository writes audible only
from curl. A dedicated `/speech` screen closed that gap first; it was then
retired once the gap was closed a second way, in `ChatTab` itself — the chat
picker lists every modality (`buildRows` in `tabs/chat/ModelList.tsx` no
longer filters), and the composer posts to whichever endpoint the picked
row's `modality` advertises. Picking a speech deployment and typing a sentence
draws the same voice/format fields `/speech` used and returns a clip instead
of a `wrong_modality` 400; there is no separate screen left to keep in step
with the picker, because the picker and the send path now read the one field.
The clip is a Blob in React state behind an object URL that is revoked when it
is replaced; `pcm` gets a readout instead of a player, because raw samples
have no container and no browser will play them.

**The Chat picker is sectioned by endpoint, and filters nothing.** Every name
`/v1/models` reports gets a row, under a sticky heading naming the route it
answers on — `POST /v1/chat/completions`, `POST /v1/audio/speech`,
`POST /v1/audio/transcriptions`. What changes per row is the composer, not
whether the row exists: voice and format for a speech model, a file chooser
and a language field for a transcription one, a message box otherwise. Two
exclusions were removed to get here and both were the same mistake — a
statement about the composer wearing a statement about the model — so the rule
now is that a row you cannot act on is a bug in the composer. `ModelRow.modality`
is the single field the heading and the send branch both read, which is what
stops a row promising a route its request does not take; `rows.check.mjs`
asserts it. The `?dep=` fallback prefers a text model, and says so when the URL
named something this picker has no row for rather than silently substituting.

**A block in flight is a request in flight, on every wire at once.** A request
block is one measured request off `queue_depth` or `outstanding`, riding the
`requests` wire of the target serving it; a response block rides the
`responses` wire at a rate off the 1 Hz tok/s figure. Nothing needs to be
selected for either to draw.

**Measured speculation is on the frame, per deployment, or it is absent.**
`MetricsDeploymentFrame.speculative` carries what the ENGINE counted about its
own drafting -- acceptance over the window, acceptance per draft POSITION, and
tokens settled per step -- read from `vllm:spec_decode_*` and differenced, so
it is what just happened rather than the engine's whole life. `null` is the
ordinary case and means "not measured", never zero: most deployments run no
draft head, and a model that drafted nothing has no acceptance rate. It is
drawn by `DeploymentInspector`'s speculative block and it sits BESIDE the fit
gate's floor-to-ceiling range, never in place of it -- that range is what is
true for a workload nobody ran, this is what happened on the one that did. A
remote row carries the key as `null` for the same reason it carries the other
counters: one reader draws both bands, and we cannot scrape somebody else's
engine. Nothing here feeds `strength.py`.

Per-position acceptance is CUMULATIVE, not conditional -- vLLM's own
definition, its dashboard divides the per-position series by the draft count --
so the figures fall away across positions rather than varying freely. The
component passes each one to `ProportionBar` unchanged rather than `?? 0`,
because that bar draws a null as a dashed empty track and a real zero as a
solid one, and collapsing the two makes "never accepted here" and "no reading"
pixel-identical.

**Remote throughput comes off the same 1 Hz frame as a deployment's.**
`MetricsHub` reports a `remotes[]` row per remote target the `StatsRegistry`
has actually seen — counters only, so an un-allowlisted key is not several
hundred rows a second. Joining `/api/topology`'s copy of the figure instead
would have been honest and arrived on a 5s poll, and a band ticking five times
slower than the one above it on the same drawing reads as a fault in the
drawing.

**Edge thickness is scaled against the 40 GB/s tensor-parallel threshold**, not
against the fastest link present, so a link drawn at full weight is a link where
TP is viable. An unmeasured link is drawn dashed, carries no figure, and offers
a measurement. A measurement saturates the link, so it is never started unasked.

**A stream gap greys values and keeps the last reading.** Not frozen as if live,
not zeroed. The lamp goes hollow so it stops claiming freshness, and the trace
breaks rather than drawing a straight line across the gap. Reconnect is
exponential backoff from 1 s to 30 s, with no reload.

**The planner is a recommendation, not a lock.** The machines and the
parallelism degrees are the operator's to set. When they overrule it, the
planner's own rejection line for the shape they chose stays on screen, whole --
not the abbreviation the mockup drew, because that line names the exchange count
and the bytes per step and it is the sentence that says why the choice is likely
to be wrong. What is *not* overridable is the arithmetic: an overruled shape
goes back through `POST /api/plan`, and the verdict, the breakdown and the Serve
button all describe the shape that will actually launch. Sending no machines and
no degrees is byte for byte the request the Serve panel sent before the fields
existed. It asks on the model's own screen, and it is the only place that asks:
the dashboard carried a second copy of this bar until 2026-09-07, holding its
context and concurrency in component state, so the one plan you could not link
to was the one on the screen you landed on.

**A launch can need more than one permission.** `serve.overrides` is the list,
each entry with the server's own sentence; each renders as a checkbox whose
label is the claim, and one Serve button appears below the stack when every box
is ticked. One launch, one button, however many permissions it took. A gate this
client does not recognise still renders and still blocks, so a newer coordinator
can add one without this client launching past it.

**No API key is rendered and there is no reveal control.** `src/api/redact.ts`
scrubs every response on the way in as a backstop; `api_key_ref` is a reference
name and is kept, anything key-shaped is replaced. Do not add an inverse.

A key can be *sent* — Settings -> Providers takes a pasted key (the "Name a
reference" option was removed from the screen; the API still takes
`api_key_ref`), and the coordinator writes it to `secrets.json` and keeps only the
name — but nothing sends one back, so the rule above is unchanged. The two
modes exist because one masked field labelled "Key reference" was the whole
bug: it looked exactly like somewhere to paste a key, took the name of an
environment variable, and said so only in prose under the table.

The add form's field is labelled with the kind's own name and hinted with its
own key shape — "OpenRouter key" over `sk-or-v1-…` — rather than "API key" over
a generic `sk-…`, so somebody arriving with a key on the clipboard can see it
is the field for it without reading anything. The hints are `keyPlaceholder` in
`settings/keyfield.ts`, and every prefix in it is one `api/keyshape.ts` already
recognises; a kind with no prefix this build knows keeps the generic hint
rather than a guess. `keyfield.check.mjs` walks the kinds the *server* says
need a key, so a kind added there is checked here without this file changing.

That field is one component, `settings/KeyField.tsx`, and it appears twice.
**Set key** on a provider's own row is the same field PATCHed rather than
POSTed. Before it existed, a wrong or expired key was fixed by removing the
provider and adding it back — throwing away its priority, budget and aliases to
change one string, and there was no other way to do it from the product. A key
pasted there always lands under the reference derate mints
(`DERATE_<ID>_API_KEY`), because that is what the coordinator does with
`api_key` on a PATCH: it reuses a reference it minted and never overwrites one
the operator brought. Where the two differ the field says so before the save,
naming the reference the provider is about to move off.

**The Models cell is a disclosure, and it reads "2 of 312".** Adding OpenRouter
used to put every model it publishes into the Models tab and into `/v1/models`
at once — a list nobody chose, and on the Models tab a freeze point. A provider
now serves only what somebody switched on, and the cell opens
`settings/ProviderModelsPanel.tsx`: one flat list of what the provider
publishes, a search box, and a plain toggle per row carrying the model's name
and nothing else. No context window, no price, no sequence count, no facets or
tabs. Those facts are worth showing where a model is being *chosen for work*;
the only question here is whether this cluster serves it at all.

The filtering is entirely server-side and no component does any of it.
`/api/providers` already carries only the enabled models, so the Models tab's
`providerRows`, the inspector's "served elsewhere", the pull picker and Spend
inherit it without knowing it happened; `/v1/models` is filtered at the router's
target index, and the chat picker reads that endpoint's local half.
`GET /api/providers/{id}/models` is the one endpoint that still answers with the
whole catalogue, each row flagged `enabled`, and this panel is its only caller.
`allowlist.check.mjs` pins that split against a live coordinator — the two
endpoints agree, the counts mean what they say, and nothing switched off is a
routing target. A green `tsc` says nothing about any of it: `Provider.models`
and `ProviderCatalogueModel[]` are near-identical shapes, so serving the
unfiltered list from the filtered endpoint typechecks perfectly and puts three
hundred models back on screen.

A toggle PATCHes the complete set rather than a delta, so clicking faster than
the network resolves to the last state the operator actually saw.

**"Backs up" is the other half of that row, and it is one field.** A provider
model whose served name equals a deployment's is merged into that name's routing
entry (`gateway/targets.py`), and `auto_policy_explained` picks `local_first`
for a name served both ways ahead of `weighted_capacity` — "a mixed fleet is a
spill decision before it is a balance decision" — so the provider takes traffic
only once every local replica stops admitting, and stops the moment one frees.
All of that was complete on the server and reachable only as
`PATCH /api/providers/<id> {"aliases": {...}}` typed by hand, which meant the
overflow valve the README leads with could not be opened from the screen.

`settings/ProviderBackupPanel.tsx` asks the one question that opens it: which
name should this provider's model answer to here. The served-name field
suggests what this cluster runs, because aliasing onto one of those is the
backup case; anything else typed is a rename, and the row says which of the two
it just did rather than leaving it to be inferred from whether traffic ever
arrives.

It composes the next alias map from `GET /api/providers/{id}/models`, not from
`/api/providers`. PATCH replaces the map wholesale and that endpoint carries
only the models the allowlist admits, so building the map from the filtered
list would silently drop the alias of every model somebody had switched off —
and switching one back on would restore it under its upstream id.

**Each row says whether its key resolves and from where**, from `key_state` and
`key_source` on `/api/providers` through `keyStateNote`. "resolves from
environment" and "resolves from secrets.json" are different facts, and the
second is the one this coordinator can replace in place. A null state is a
provider port that cannot answer and reads as "state unknown", never as a
missing key: putting a warning beside a working provider on nothing but the
absence of a method is worse than admitting the gap. The vocabulary is not
restated here — `keyfield.check.mjs` reads it out of the server's own
`key_status` and fails when a state grows there with no sentence for it.

The screen deciding what is a name and what is key material is
`src/api/keyshape.ts`, a port of the server's `looks_like_secret`, shared by
`redact.ts` and the add form. `src/tabs/settings/keyfield.check.mjs` asserts the
two sides still agree by running the Python — a drift is invisible to `tsc` on
both sides, and one already shipped: `redact.ts` tested a reference against
`/^[A-Z][A-Z0-9_]{0,63}$/` while the server accepted `my-openrouter-key`, so a
correctly-configured name rendered on screen as `***`.

## Deliberately not built

Per `00-architecture.md` §1: no WAN endpoint, no chat history, no log browser,
no deep-dive metrics page. The main view's readouts are the whole metrics
surface.

§1's "model catalog browser" was reversed deliberately and is recorded in that
file's section 1 amendment appendix. The Models tab is ONE list over five
sources at once -- the curated shortlist, the weights already on disk, what is
running, what each provider publishes, and the hub -- folded so that a model
which is several of those at once is one row that says so. Opening a row gives
its quantization ladder: every variant with the repository that carries it, its
measured size, and a fit verdict from the same gate a launch goes through. It
is not the catalog §1 refused: a catalog lists what exists, this answers what
runs here. Settings carries the reversal on screen under "Scope changed".

§1's "chat interface" half was reversed deliberately and is recorded in that
file's integration appendix. The Chat tab is a client for `/v1/models` and
`/v1/chat/completions`, both of which already existed; it adds no backend
surface and stores nothing, in the browser or on the coordinator. The history
half of the non-goal stands.

It lists the *local* half of `/v1/models` -- the names carrying `local` in
`target_kinds`, which is the gateway saying a deployment in `ready` or
`degraded` is answering for them. The whole endpoint is the router's target
index, so on a coordinator pointed at OpenRouter it is four hundred-odd rows of
somebody else's hardware with the one thing this cluster runs somewhere inside
it; and a browser for a provider's catalogue is the "model catalog browser" §1
also rules out. Deployments that are not serving yet are not listed either --
they used to be, disabled and captioned with their state, and that was
reversed: every row here can answer, and a launch in flight is reported by the
empty panel's own sentence and by the Dashboard. `chat/rows.check.mjs` pins all
of it against a live coordinator, because `ServedModel[]` is the same type
filtered or not and deleting the filter typechecks perfectly.

The picked model is `?dep=`, the app's selected deployment, rather than a
second private notion of the same thing -- the row set and `selDep` have the
same domain, so `/chat?dep=<served name>` opens on that model the way
`/cluster?node=` opens on that machine.

## The folder itself

Everything above describes what the app does. This part describes the folder
that builds it and gates it: six npm scripts, one runner that discovers its own
suite rather than listing it, three tsconfigs of which only two check anything,
and two mockup trees that are tracked in git, never built and never served.

## Files at the top of `derate/core/frontend/`

| File | Lines | What it owns |
|---|---|---|
| `check.mjs` | 184 | the whole UI suite -- discovery, one probe per requirement, three separate columns |
| `index.html` | 13 | the Vite entry: `#root`, `color-scheme: light dark`, `/src/main.tsx` |
| `package.json` | 32 | the six scripts, and the dependency set the image installs |
| `package-lock.json` | 1809 | tracked, because the image build runs `npm ci` |
| `vite.config.ts` | 33 | the dev proxy -- `/api` with `ws: true`, `/v1` -- and `dist/` without sourcemaps |
| `tsconfig.json` | 4 | a solution file with `"files": []`; the reason a bare `tsc --noEmit` checks nothing |
| `tsconfig.app.json` | 21 | the only project that covers `src/`: strict, `noUncheckedIndexedAccess` |
| `tsconfig.node.json` | 15 | covers `vite.config.ts` and nothing else in the folder |
| `.gitignore` | 11 | which previews and captures are output rather than source |
| `scripts/app-shots.mjs` | 173 | captures a running app's screenshots for its catalog folder; `python3 -m backend.serving.apps shots` runs it, and `src/check/app-shots.check.mjs` pins its flags |

## `check.mjs`

The runner, and the reason `npm run check` means something. `walk(src)` recurses
for `*.check.mjs` and sorts what it finds -- 59 verifiers today -- because a
hard-coded list stops covering a verifier the moment somebody adds or renames
one, which is the same failure as not having the verifier at all. The list it
replaced lived in the project's working notes and had drifted to naming ten of
the seventeen then in the tree, several of which were not in the repo.

`requirements()` reads the first 4096 bytes of each file for a `// requires:`
line and `src/check/requires.mjs` parses it (pinned by `requires.check.mjs`).
Every word before a `--` is a requirement (`browser coordinator` is two), and
the first one that is not met decides, with an unknown word, which is fatal,
winning over a skip; an empty line or a bare `fixtures` is such a word.
`coordinator` fetches `$DERATE_CHECK_ORIGIN/api/topology` (default
`http://localhost:8088`) on a 2 s `AbortSignal.timeout`; `python` runs
`python3 -c 'import sys'`; `browser` calls `findBrowser()`; `fixtures $NAME`
asks whether that variable is set; no line at all means hermetic. Sixteen
verifiers declare something, forty-three declare nothing. Each requirement is
probed once and memoised by key, so thirteen coordinator verifiers cost one
request.

Three behaviours are load-bearing. **An unknown requirement is `fatal` -- a
FAIL, never a skip**: somebody invented a word, and quietly not running the file
is the wrong answer to that. **A skip is its own column, named, never folded
into the passes**; `--strict` (or `DERATE_CHECK_STRICT=1`) turns each one into a
failure. And the last thing the file does is compare `passed + failed + skipped`
against the verifiers it chose, printing `refusing to report a result` and
exiting 1 when they disagree -- the one way a runner can lie about having run.

A positional argument filters by substring against the path; matching nothing
exits 1 with `no verifier matches`, rather than reporting zero passed.

## `index.html`

Thirteen lines: a `#root` div and `<script type="module" src="/src/main.tsx">`.
Vite rewrites it into `dist/index.html` with the hashed asset tags, and those
hrefs are absolute (`/assets/index-<hash>.js`), which is what lets the
coordinator answer `/models/meta-llama/Llama-3.1-8B` with this same document --
see `_UIStatics.get_response` under **URLs** above. `<meta name="color-scheme"
content="light dark">` is the only theming that exists before any stylesheet
loads; it gets the browser's own scrollbars and form controls right on the first
paint, and `theme.ts` takes over by swapping `data-theme` on the root element.
`src/shell/screens.check.mjs` asserts that `#root` has height on every
destination, because "it mounted" is not a type and a blank page passes both a
green `tsc` and every pure-function verifier.

## `package.json`

Six scripts, and `build` is the one worth reading: `tsc -b && vite build`, so a
build fails on a type error before it emits anything. `typecheck` is
`tsc -b --noEmit`, `check` is `node check.mjs`, `screens` is
`node src/shell/screens.check.mjs --capture-only` -- the same verifier as under
`npm run check`, with its assertions turned off so it only writes PNGs. `dev`
and `preview` are bare Vite.

Seven runtime dependencies: `react` and `react-dom` 18.3, the two `@fontsource`
IBM Plex families (self-hosted, never a CDN), `@xterm/xterm` with
`@xterm/addon-fit`, and `uplot`. The last two are argued for above and not
re-argued here. In devDependencies, two are there for the gate rather than the
build: `esbuild`, which `src/check/harness.mjs` uses to bundle a TS module so
node can import it, and `playwright-core`, which is the dependency instead of
`playwright` precisely because it never downloads a browser.

## `package-lock.json`

Tracked, and the thing that makes the image's bundle reproducible: stage 1 of
the repo-root `Dockerfile` runs `npm ci --no-audit --no-fund` and falls back to
`npm install` when that fails. The fallback is why a missing lockfile would not
break the image build -- it would silently make every dependency resolve to
whatever was newest on the day the image was built, on a bundle that is then
copied to `/opt/derate/derate/core/frontend/dist` and served to every operator.

## `vite.config.ts`

The dev server on 5173 and its two proxies. `/api` and `/v1` go to
`$DERATE_GATEWAY`, defaulting to `http://localhost:8080`; production has no
proxy at all, because the coordinator serves the built assets from its own
origin and both prefixes are same-origin there.

**`ws: true` on `/api` stopped being optional when the node terminal landed.**
`http-proxy` does not forward an HTTP `Upgrade` without it, so the shell socket
fails its handshake under `npm run dev` and the terminal simply never connects
-- with no `/api` error anywhere to trace it to. Production is unaffected either
way, which is exactly what makes the bug hard to find from the deployed shape.

`process` is hand-declared at the top rather than pulling in `@types/node` for
one variable. `build` sets `outDir: 'dist'` and `sourcemap: false`: `dist/` is
served unauthenticated by the coordinator, and a map would hand anyone on the
LAN the whole commented source.

## `tsconfig.json`

Four lines: `{"files": [], "references": [...]}`. **A bare `npx tsc --noEmit`
therefore resolves no sources and exits 0 on any tree, including one that does
not compile.** The two gates that do work are `npm run typecheck` (`tsc -b`,
which follows the references) and `npx tsc -b --force`. The `--force` matters on
a second run: each referenced project writes a `tsbuildinfo` under
`node_modules/.tmp/`, so an incremental build that believes it is up to date
prints nothing and looks identical to a clean pass.

## `tsconfig.app.json`

`include: ["src"]`, and the only project that ever looks at the application.
`strict`, plus `noUnusedLocals`, `noUnusedParameters`,
`noFallthroughCasesInSwitch` and `noUncheckedIndexedAccess` -- the last is the
one that shapes the code, because it makes every `rows[i]` a `T | undefined` and
every array lookup in the layout and table code say what it does when the index
is off the end. `jsx: react-jsx`, `moduleResolution: bundler`,
`allowImportingTsExtensions` and `noEmit` are the Vite-shaped half; `noEmit` is
why `tsc -b` is a checker here and never a compiler.

## `tsconfig.node.json`

`include: ["vite.config.ts"]`, and that is the whole project. Its `lib` is
`ES2023` with no DOM, which is the reason `vite.config.ts` declares `process`
for itself rather than being handed node's globals. Nothing else in the folder
is covered by it -- `check.mjs` and the 24 `*.check.mjs` files are JavaScript,
`allowJs` is set in neither project, and they are checked by being run.

## `.gitignore`

Eleven lines, and it is the file that says which artefacts in this folder are
output. `node_modules/`, `dist/`, `*.tsbuildinfo`, `.history-check-*/` and
`screens/` (written by `src/shell/screens.check.mjs`, regenerated on demand,
and not reviewable in a diff). What is deliberately *not* ignored is `mockups/`
and `mockups-next/`, which is the whole of the next section.

## The folder map

`src/` is the application, and each of its folders documents itself:

| Folder | What it is |
|---|---|
| [`src/api/`](./src/api/README.md) | the wire: types mirrored from the frozen contracts, the client, and the credential scrub |
| [`src/check/`](./src/check/README.md) | `load()` and `report()`, the two chores every verifier used to hand-roll, and where the Chromium is |
| [`src/components/`](./src/components/README.md) | the primitives every screen is built from -- `Readout`, `Lamp`, `Verbatim`, `SegmentBar`/`ProportionBar` out of `Bars.tsx`, `Section`/`Disclosure` out of `Panel.tsx` |
| [`src/inspectors/`](./src/inspectors/README.md) | the two detail surfaces: a deployment, and a machine |
| [`src/shell/`](./src/shell/README.md) | header, app shell, the one sheet, and the verifier that opens the real screens |
| [`src/sidebar/`](./src/sidebar/README.md) | roster, plan, routing, activity, cost |
| [`src/state/`](./src/state/README.md) | polled resources, the 1 Hz metrics stream, the URL scheme, and selection |
| [`src/styles/`](./src/styles/README.md) | the token layer, the reset, and the ported structural chrome |
| [`src/tabs/`](./src/tabs/README.md) | one folder per destination, plus the screen component that composes it |

Four files sit loose in `src/`, under no folder of their own, and
[`src/README.md`](./src/README.md) is where they are documented: `main.tsx`,
which is the font and stylesheet imports plus the provider order and nothing
else (`RouterProvider` outermost, because the URL decides what mounts);
`format.ts`, whose `fmt` returns an em dash for a missing reading and never a
zero; `theme.ts`, which stores `derate.theme` in `localStorage` and applies dark
as a `data-theme` swap that touches no component; and `vite-env.d.ts`, one
reference line.

The rest of the top level is generated or installed, and none of it is in git:
`dist/` (the bundle, and the deployment), `screens/` (the PNGs plus
`console.txt`), `node_modules/`, and the
`.history-check-*/` scratch directories.

## The mockups are tracked, and nothing imports them

`mockups/` (`derate.html`, 1407 lines, and `first-run.html`, 604) and
`mockups-next/` (`derate.html` plus ten scripts and two stylesheets) are 25
tracked files that are never built, never bundled and never served. They are the
design reference: `src/styles/derate.css` calls `mockups-next/styles/derate.css`
"the design source of truth -- read it for what any of this looks like
assembled".

**Fourteen source files carry a `Ported from mockups-next/...` header**, naming
the mockup function they came from *and* what did not survive the port. That
second half is the part worth copying when you add one:
`sidebar/PlanSection.tsx` records that the mockup's `#whyBox` was hand-written
markup keyed on a fixture's shape, and that the real deployment carries
`plan.reason` and `plan.rejected` instead, so the markup was dropped rather than
translated. Twenty-two source files name a mockup path somewhere, so eight
cite one in a comment without carrying the ported-from header.

Both trees vendor their own woff2 copies of IBM Plex under `fonts/`, and the
HTML says why in a comment at the top: the gateway binds to the LAN, so a Google
Fonts `<link>` cannot resolve on a LAN-only or air-gapped box -- it blocks first
paint until it times out, then falls back to a system stack and loses the
tabular figures this whole instrument panel depends on. `mockups-next/js/` is
classic scripts and deliberately not ES modules, because every generated
`onclick=` in it resolves against global scope.

## The seam with the coordinator

`dist/` is the only artefact this folder ships. `derate/core/backend/serving/gateway/app.py`
mounts it last, at `/`, from `settings.ui_dir` (`DERATE_UI_DIR`) -- last because
Starlette matches in registration order and a mount at `/` shadows every router
registered below it. The mount reads the directory per request, so a rebuild
into `dist/` is live on a running coordinator with no restart; equal hashes
between `dist/index.html` and what `GET /` actually serves is the only proof
that it landed.

In the image, stage 1 of the repo-root `Dockerfile` runs `npm ci && npm run
build`, copies `dist/` to `/opt/derate/derate/core/frontend/dist`, and the runtime stage sets
`DERATE_UI_DIR=/opt/derate/derate/core/frontend/dist`. `SKIP_UI=1` swaps in a two-line placeholder
`index.html` instead; a release build never sets it, because a UI that does not
compile should fail the image.

```bash
DERATE_GATEWAY=http://localhost:8088 npm run dev     # dev: proxy to a real coordinator
npx vite build && curl -s localhost:8088/ | grep -o 'assets/index-[^"]*\.js'   # deployed: same hash or it did not land
```

## More things that look like details and are not

**`npx vite build` bundles without typechecking, and that is a feature in a
shared checkout.** `npm run build` is `tsc -b && vite build`, so it fails on a
peer's in-flight type error in a file you never touched. Running the bundler
alone tells you whether the breakage is yours. It is not a substitute for the
gate -- it emits a `dist/` from code `tsc -b` would refuse.

**A verifier may declare several requirements, and must declare all of them.**
Until 2026-11-24 the grammar was one word plus an argument, so
`// requires: browser coordinator` probed only the browser and the coordinator
half never ran: with no login those verifiers failed from their own `fetch`
rather than skipping. `src/shell/screens.check.mjs` now declares
`browser coordinator python`, the last for the python3 it shells out to for the
server's own `Redactor`.

**The `screens/` PNGs are the only thing here that sees what shipped.** Every
other verifier checks a pure function -- the URL scheme, the graph layout, the
quantization ladder, the QR encoder -- which is the right shape for most of what
goes wrong and leaves the whole render untouched. `screens.check.mjs` enumerates
`DESTINATIONS` out of `state/routes.ts` rather than listing paths, and
`DESTINATIONS` is itself `Object.keys(SEGMENT)` rather than a list written
beside it. The header this replaced already claimed "one per destination in
state/routes.ts" while walking a literal array, and `/speech` was invisible to
the only verifier that opens a browser for as long as that was true. Eight
destinations today (`/apps` joined on 2026-11-30), and the stale `speech.png` is still sitting in `screens/`.

**Off-site failures are recorded and deliberately not gated.** The screens
transcript lands in `screens/console.txt`, one line per destination with the
`#root` height, the console error count and the non-2xx asset count. Publisher
avatars come from huggingface.co and 429 in bulk; failing the gate on somebody
else's rate limit would make the run's colour a fact about the network.

**`.history-check-*/` is in the ui root on purpose, not in `/tmp`.**
`src/state/history.check.mjs` bundles `history.ts`, which reaches React through
`state/backend`, and a bundle in `/tmp` has no `node_modules` above it to
resolve that from. The directory is `mkdtemp`ed and removed by the last line of
the file, so every one still on disk is a run that was killed or that threw --
there were eleven when this was written.

**One metrics stream per browser, and hidden tabs do not poll.** The
coordinator is plain HTTP/1.1, where a browser allows six connections to one
host across all its tabs. Each tab used to hold its own
`/api/metrics/stream` for as long as it existed, so five open tabs left one
socket for every request of every tab. On 2026-12-10, measured on spark-26af,
one browser held six connections, five of them streams. Requests crossed one at
a time, a tab's `/api/cluster` read never landed, and the Models board and the
Cluster tab drew no machines, with every response a 200 and no console error.
`api/sharedStream.ts` now gives the stream to whichever tab holds a Web Lock.
That tab republishes each frame on a BroadcastChannel, and closing it hands
the lock, and so the stream, to the next tab. A tab you are looking at takes
over from a holder that has been silent for `QUIET_MS`. `useKeyedResource`
skips its interval while the tab is hidden and reads at once when the tab
becomes visible again. `sharedStream.check.mjs` pins the handover with fakes, and
`sharedStream.browser.check.mjs` counts the open streams across five real tabs.
Against the build from before this change it counts five. Do not open an
`EventSource` anywhere but through `shareStream`.

## Failure behaviour

- **No coordinator on `$DERATE_CHECK_ORIGIN`.** Six verifiers skip, each named
  with `no coordinator on <origin>`; `--strict` makes each a failure. The
  screens verifier is the exception above and fails instead.
- **No Chromium in the Playwright cache.** `findBrowser()` returns the reason
  and nothing is downloaded -- a gate that reaches for the network to decide
  whether it can run fails for reasons that have nothing to do with the code.
- **`$HISTORY_FIXTURES` unset.** One skip. Run on its own, that verifier prints
  the four `curl` lines that capture the payloads.
- **No `python3`.** `api/contracts.check.mjs` and
  `tabs/settings/keyfield.check.mjs` skip; both compute their expectations by
  running the server's own Python, so there is nothing to fall back to.
- **A filter matching nothing.** Exit 1 and `no verifier matches <args>`, never
  a green run over an empty set.
- **Discovery and accounting disagree.** `refusing to report a result`, exit 1.
- **`dist/` absent when the coordinator starts.** One warning,
  `DERATE_UI_DIR=... does not exist; not serving the UI`, and the API stays up.
  The UI is optional to the gateway; every test and the day-0 stub run with no
  UI directory at all.

## Four things this folder deliberately does not have

**A test runner.** No vitest, no jest, no jsdom. The `*.check.mjs` files are the
suite and each exists because a specific class of bug is invisible to types;
`check.mjs` runs them and `src/check/harness.mjs` is the prelude a new one
starts from. Add to them rather than trusting a green `tsc`.

**A browser download step.** `playwright-core` over `playwright`, an explicit
`executablePath`, and use-what-is-here.

**A CDN, for anything.** Fonts are vendored through `@fontsource` in the app and
as woff2 files in both mockup trees, for the reason the mockup comment gives.

**A second data path for "no cluster".** `src/api/fixtures.ts` and
`VITE_API_MODE` went with the derate port and are argued about under **Running
before there is a cluster** above; the dev proxy pointed at a real coordinator
is what replaced them.

## Rules that used to live in `CLAUDE.md`

Each paragraph here was a rule in the root `CLAUDE.md` until 2026-12-08. It was moved,
word for word, because it only matters while you are editing this package.
Dates and measurements in it are from when it was written.

**Bare `npx tsc --noEmit` typechecks nothing here** and exits 0 on any tree:
`derate/core/frontend/tsconfig.json` is `{"files": [], "references": [...]}`, so it resolves no
sources. The real gates are `npm run typecheck` (`tsc -b`) and `npx tsc -b
--force`; `npx vite build` bundles *without* typechecking, which is how you tell
your own breakage from a peer's in a shared checkout.

There is no UI test runner: typecheck plus the `*.check.mjs` verifiers are the
whole gate, and each one exists because a specific class of bug is invisible to
types. Add to them rather than trusting a green `tsc`.

`derate/core/frontend/check.mjs` (`npm run check`) is how they are run. It **discovers** them --
never a list, because a list stops covering a verifier the moment somebody adds
or renames one -- and it reads what each needs off a `// requires:` line at the
top of the file: `coordinator` (a gateway on `$DERATE_CHECK_ORIGIN`, default
:8088), `python`, `browser`, `fixtures $NAME`, or no line at all for the ones
that need nothing but the checkout. Absent means hermetic, which is the safe
default: a verifier that forgets to declare something fails loudly on a machine
without it rather than being skipped everywhere forever.

**A skip is never a pass.** Unmet requirements put a verifier in its own column
with the reason printed, never folded into the passes; `--strict` turns each one
into a failure, which is the mode for this box, where the coordinator *is* up.
Two verifiers used to `process.exit(0)` when they could not reach a coordinator,
which made "checked nothing" and "checked everything" the same exit code.

Writing a new one starts at the first assertion -- `src/check/harness.mjs` has
`load()` (esbuild-bundles a TS module so node can import it) and `report()`
(PASS/FAIL, the counter, the exit code). Each verifier is still a program you
can run on its own, and that is still the inner loop.

**`npm run screens` is how you look at the result.** `src/shell/screens.check.mjs`
drives the Chromium already in the Playwright cache -- nothing is downloaded --
over every destination in `state/routes.ts` and writes `derate/core/frontend/screens/<dest>.png`.
Under `npm run check` it also asserts: no console error, no uncaught rejection,
nothing non-2xx from the coordinator, a `#root` with height, that everything
laid out in a row sits on one line (`src/check/alignment.mjs`: controls in a
flex row share a centre, a table row's cells a baseline, measured at 1440, 1024
and 390 because wrapping is what breaks it -- a `.chips` group's bottom margin
in a centred row is the usual offender), and, against the
server's own `Redactor` primed with the real stored values, that no key is on
screen. Open the PNGs -- that is the only thing here that sees what shipped
rather than inferring it from source. Off-site failures are recorded in
`screens/console.txt` and deliberately not gated. That file currently records
`errors=0 assets=0` on every destination: the publisher avatars used to come
from huggingface.co and 429 in bulk, and `resolver/avatars.py` ended that --
the coordinator fetches each mark once ever, keeps the bytes and serves them
from `/api/publishers/<owner>/avatar`, same-origin.

**A publisher's mark is drawn by `OwnerMark` and subscribed to ONCE PER LIST.**
`owner.ts::avatarUrl` is synchronous and answers `null` until its batch lands,
so a list that does not call `useAvatars` sits on monograms for ever and reads
as a feature that does not work. The other half of the rule is why the
component may not subscribe for itself: several hundred cards each holding
their own state would re-render the whole grid several hundred times as one
batch settles. `owner.ts` stays React-free for a second reason -- `rows.check.mjs`
bundles it with `platform: 'neutral'`, so a `useState` in there breaks a
verifier rather than a screen.

**No API key is ever rendered -- with one exception.** `derate/core/frontend/src/api/redact.ts`
scrubs responses on the way in, by field name for provider keys and by value
(`derate-<id>_<secret>`) for derate's own. Do not add an inverse. The exception,
added 2026-11-17: a `derate-` secret is shown exactly once, in
`components/RevealModal.tsx`, from the `secret_once` field of exactly three
responses -- `POST /api/setup/admin`, `POST /api/keys`,
`POST /api/keys/{id}/rotate` -- which `client.ts` fetches through
`reqUnscrubbed()`. Nothing else may use it. The server keeps only a sha256 of
the secret, so there is no second reveal to build. The same modal also shows an app's generated dashboard password
(`login.password_once` from `POST /api/apps/{id}/install` and
`POST /api/apps/{id}/password`, added 2026-11-30). That is not a `derate-` key
and comes through the ordinary scrubbed `req()` -- `KEY_LIKE` does not match
`password_once`, and `apps.check.mjs` fails if it ever starts to. derate
writes it nowhere; it lives in the app container's environment.

### The URL scheme, as `CLAUDE.md` stated it

Added 2026-09-07. The path names the screen (`/dashboard`, `/models`,
`/cluster`, `/chat`, `/apps`, `/usage`, `/settings`, plus `/setup`, which is
a real destination and off the nav) and that screen's own subject
(`/models/<model id>`, `/usage/requests/<id>`, `/usage/keys/<id>`); the query names what is selected (`?node=`, `?link=`,
`?dep=`, `?open=node:spark-01`, `?open=app:hermes`, `?ctx=`/`?seq=`, and `/usage`'s own `?win=`). `/usage`'s pane
(Overview, Requests, Rate limits, Keys) is a path segment, `Route.sub`; the old `/spend`, `/keys` and
`/requests` paths are parse-only aliases since 2026-11-18, rewritten to `/usage...`.
`/settings`'s section (`/settings/connection` ... `/settings/about`, `SETTINGS_SUBS`)
is a path segment too, `Route.section`, and always spelled out -- a bare
`/settings` opens Instance when `?node=` is set, so omitting the default would
not round-trip. `derate/core/frontend/src/state/
routes.ts` is the scheme -- pure, verified by `router.check.mjs` --
`router.tsx` is the provider, and `selection.tsx` reads and writes it so no
call site knows a URL is involved. Selecting replaces, opening pushes. Details
and the reasoning are in `derate/core/frontend/README.md` under **URLs**.
`/usage?dep=<served model or deployment id>` opens Rate limits and canonicalizes
to `/usage/rate-limits?dep=…`. That pane separates live cooldowns from the
durable 429 request log. `?provider=` and `?target=` narrow attribution;
Requests also accepts them and `?status=429`. New upstream failures retain
sanitized reasons and retry delays in `attempt_chain`, including logical
429s received after a translated stream's HTTP 200 headers were sent.

This list said `/storage` and did not say `/setup`. Storage has never been a
destination -- `tabs/storage/*` is three cards composed inside `SettingsTab`
-- and a `Dest` that is not in `SEGMENT` parses as the dashboard and renders
`/undefined`, silently, which is why `router.check.mjs` now walks the whole
`Dest` union rather than a hand-kept list of paths.

`/speech` existed briefly as the only way in the product to send
`POST /v1/audio/speech`, on the argument that the chat picker filtered audio
models out and so a TTS deployment was visible everywhere and reachable from
nowhere. That filter was removed instead: the chat picker now lists every
modality, `ChatTab` posts to the endpoint the picked row advertises (text and
embedding to `/v1/chat/completions`, a speech row to `/v1/audio/speech`), and
the composer grows a voice/format pair or a file chooser to match. `/speech`
was retired on 2026-09-08 once it had nothing left that `/chat` did not
already do.
