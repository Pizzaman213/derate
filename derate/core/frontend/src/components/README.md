# components

Thirteen files, imported by 43 modules across `tabs/`, `sidebar/` and
`inspectors/` — `shell/` is the one screen folder that takes nothing from here.
Each one exists to make a design rule structural rather than remembered: a
server sentence that cannot be paraphrased because the component that renders it
has no code path that would, a missing reading that cannot be drawn as a zero
because null takes a different picture, a refusal that cannot be waived without
ticking a box whose text names the measurement being waived.

The dependency runs one way. Nothing here imports from a screen; the only
non-React imports in the whole folder are `../format`, `../api/types` and a
few components' own neighbours — `CacheTable.tsx` takes two, and `Select.tsx`/
`Combobox.tsx` each take `listNav.ts` and `useDismiss.ts`.

## Layout

| File | Lines | What it owns |
|---|---|---|
| `Verbatim.tsx` | 73 | planner and fit-gate strings, rendered exactly as received |
| `Readout.tsx` | 56 | the fixed-width mono numeric readout, and what it does when the stream stops |
| `Lamp.tsx` | 38 | the one indicator lamp: live / warn / fault / idle, filled or hollow |
| `Bars.tsx` | 307 | `SegmentBar` (the memory breakdown against the line the verdict used), its `SegmentKey`, and `ProportionBar` |
| `segmentAt.ts` | 45 | which SegmentBar term the pointer names, slivers under a pixel included (pure; `segmentAt.check.mjs`) |
| `OverrideGate.tsx` | 76 | a refusal the operator may overrule, and the sentence they read first |
| `CacheTable.tsx` | 156 | one node's downloaded weights, largest first, deletable only where deletion is allowed |
| `Copyable.tsx` | 46 | a command block with a copy button that works on a plain-HTTP LAN address |
| `Panel.tsx` | 75 | `Section` and `Disclosure` — rules, not gaps and shadows |
| `Popover.tsx` | 93 | a field-sized disclosure that hands `close` to its children |
| `Select.tsx` | 237 | a closed-choice dropdown, styled to replace a plain `<select>` |
| `Combobox.tsx` | 158 | free text with filtered suggestions, styled to replace `<input list>` + `<datalist>` |
| `SubTabs.tsx` | 61 | a pane's tab bar; past four on a phone, a `Select` |
| `StackTable.tsx` | 44 | a table whose rows become labelled blocks on a phone |
| `SheetBar.tsx` | 20 | Back and a title, held at the top of a full-screen sheet on a phone |
| `TapRow.tsx` | 48 | one full-width row of a `.taplist`: the whole row is the target |
| `Filters.tsx` | 50 | a list's filter row; on a phone it folds behind one button that counts what is on |
| `holdTaps.ts` | 31 | swallows presses for half a second after a phone's bottom list closes, so they miss what it covered |
| `PhoneNote.tsx` | 11 | the words of a `title`, printed under its control on a phone |
| `focusTrap.ts` | 81 | Tab containment, and `useModalKeys`: focus in once, Tab inside, Escape out |
| `listNav.ts` | 70 | pure index/filter arithmetic `Select` and `Combobox` share — not a component, see below |
| `useDismiss.ts` | 60 | the pointerdown/Escape/blur trio `Select` and `Combobox` share, lifted out of `Popover.tsx` |

## `Verbatim.tsx`

`Verbatim({ text, size })` and `VerbatimList({ items })`. The most-imported file
here — 22 modules take one or both. `Verbatim` is a `<p>` with
`whiteSpace: 'pre-wrap'`, `fontWeight: 400` and `color: var(--ink)`, and no
other behaviour: there is no truncation, no line clamp, no summary mode and no
sentence-casing, so no call site can apply one by accident. The strings it
carries are `derate/core/backend/models/fit/`'s refusals and `derate/core/backend/models/planner/`'s
reasons, which name the term that blew the budget and the specific change that
would work. Shortening one does not tidy the screen; it deletes the sentence
that says what to change.

`size` is `'body' | 'label' | 'unit'` and is **scale only**. Every size keeps
`--ink`, including `unit`, even though `.unit` in `styles/base.css` is
`var(--ink-muted)`: a `.unit` is muted because it is chrome, and a sentence the
server wrote is content no matter how small it is set.

`VerbatimList` is the planner's rejected list, one line per `<li>`, muted, each
behind an `aria-hidden` `×` in a `10px 1fr` grid, still `pre-wrap`. An empty
array returns `null` rather than an empty `<ul>`.

## `Readout.tsx`

`Readout({ value, decimals, unit, width, size, align, stale, tone, title })`,
imported by 8 modules. `width` is in `ch` and lands as `minWidth: '<n>ch'`
beside `fontVariantNumeric: 'tabular-nums'` — mono plus tabular figures makes
`1ch` exact, so reserving the widest expected value means a number crossing from
two digits to three moves the digits and never the unit. That is the whole
reason for the mono face. `derate/core/frontend/README.md` records the check: over twelve samples
the dashboard hero cycled through nine values with its left edge, box width and
the caption below it all fixed to the pixel.

The value goes through `fmt()` from `../format`, which returns an em dash for
`null` and for anything non-finite. A missing reading is shown as missing.

`stale` is the other half. When the stream is down the digits go to
`--ink-muted` and **the last reading is kept** — not frozen looking live, and
not zeroed. `TONE` maps five names onto `--ink`, `--live`, `--warn`, `--fault`
and `--ink-muted`; `stale` overrides whichever was chosen. The unit rides in a
separate `.unit` span with a 4px margin, outside the reserved width.

## `Lamp.tsx`

`Lamp({ signal, hollow, label, size })`, 38 lines and 16 importers — the second
most-used file in the folder. Four signals map to four tokens: `live`, `warn`
and `fault` to their own, `idle` to `--ink-muted`. The docstring is the rule:
*if it is coloured, something is actually true.*

`hollow` is the state the product needs and most status dots do not have. It
draws the same hue as a `1.5px` inset ring over a transparent centre, and it
means **we are not currently hearing from the source** — the lamp stops claiming
the state is fresh without pretending the state changed. A node that has gone
quiet is not a node that turned green, and it is not a node that turned red
either.

The dot is `role="img"` with both `aria-label` and `title` set from the required
`label` prop, so the colour is never the only carrier of the claim.

## `Bars.tsx`

Two bars and one shared thesis: colour reports state, never category.

`SegmentBar({ segments, usable, ceiling, height, format })` draws the fit gate's memory
breakdown. `usable` is the line the verdict was measured against and the **only**
one the overrun test uses (`overruns = usable != null && total > usable`);
a segment whose end passes it paints `--fault` whole. `format`, given, makes the
bar hoverable: a pointer surface taller than the bar names the term under the
pointer at once (term, size, "limiting"), with no native `title` racing it.
Which term is `segmentAt.ts`, checked by `segmentAt.check.mjs`: a browser
reports the pointer in whole pixels, so a sliver under a pixel wide (147 MiB on
a 120 GiB card) would otherwise never be named; it may take the last pixel of
a wide neighbour. `SegmentKey({ segments, usable, format, label })`
is the visible key: every term, its size, the limiting one named. Bar and key
both read `paint()`, one function, so a swatch cannot disagree with its
segment; draw the key once beside however many bars share the segments, not
under each. A `null` budget is not a budget of zero — no
line is drawn and no fault region appears, rather than implying everything fits.
`span` is `max(total, usable, ceiling) * 1.02`, so the total and both lines are
always on screen and an overrun puts the line partway across where it can be
seen. `Segment.limiting` — the term the gate named — is **outlined** in `--ink`,
not recoloured, because a recolour would make one memory term look like a
verdict.

`ceiling` is context only: the static ceiling drawn behind the blocks when
`usable` is the live figure. It is a dashed `--ink-muted` hairline at
`zIndex: 0`, which the segments paint over so it reads as "the old ceiling, now
covered", while the live line is 2px solid `--ink` at `zIndex: 1`. Weight and
dash separate the two, never hue. `showCeiling` demands all three of
`ceiling != null`, `usable != null` and `ceiling > usable` before `COINCIDENT`
(0.01) is consulted, so a ceiling handed over without a live line, or at or
below one, is never drawn at all; `COINCIDENT` then suppresses one within a
hundredth of the span of the live line, where two rules would render as a
smudge. `shade(i, n)` walks one colour from 0.85 down by `0.55/(n-1)`.

`ProportionBar({ value, width, height, tone, label })` is the null/zero rule in
four lines of style. `value: null` draws a dashed `--rule` outline over a
transparent track and no fill; a real value draws a solid border over
`--panel-recessed` with a fill inset from the right. A missing value must never
be pixel-identical to zero — a solid 0% bar states that a transfer nothing has
measured is 0% done. `derate/core/frontend/README.md` traces this to the sidebar's Activity rows,
where a download with no reported total yet gets `value: null` and only the
checkpoint loader, which counts its own shards, ever supplies a real fraction.
The fill clamps with `Math.max(0, Math.min(1, value))`, and the bar is
`role="img"` with a required `label`.

## `OverrideGate.tsx`

`OverrideGate({ reason, sentence, checked, onChange, onLaunch, launching,
launchLabel = 'Serve anyway' })`. Two surfaces reach a refusal from opposite
directions. `tabs/models/useModelSession.ts` learns about it before anything is
sent: `gatesOf` (`tabs/models/gates.ts`) builds a `gates` list from
`serve.overrides`, falling back to one gate synthesised from
`serve.override_required` for a gateway that predates the list, and
`tabs/models/VerdictBox.tsx` — the module that imports this component — draws
them. The same session also learns about a refusal from a 409 after trying, and
there are two of those: `live_memory_insufficient` reopens on
`allow_over_live_memory`, `pull_over_memory` on `allow_over_memory`
(`gates.ts::refusalCode`). Matching only the first left a real pull refusal
rendering as a bare red line with the way past it unreachable; a mapped 409 now
joins the same `gates` list. `tabs/cluster/blocks/ModelBlock.tsx` is the second
importer. So this component takes no verdict and no plan — only the two strings
and the callbacks — and each caller builds the sentence from what it actually
knows.

**The checkbox label is the claim, not "I understand".** A box whose text does
not name the measurement it is waiving can be ticked without reading it, which
is the failure the gate exists to prevent. `reason` renders in `--fault` with
`pre-wrap`, verbatim: it names the numbers the gate used and a rewrite would
drop them.

`onLaunch` is optional because one launch can need several permissions.
`VerdictBox.tsx` maps over its `gates` array rendering one claim and one checkbox
each and passes no `onLaunch`, so no gate draws a button; the box's own primary
button appears once `canServe` (`gates.ts::canServeWith`) is true — one launch,
one button, however many permissions it took. While boxes are outstanding and
there is more than one, a `<n> of <m> agreed` line sits under them, because
otherwise ticking the first box appears to do nothing. Where a caller does hand
the gate the button through `onLaunch`, it renders only once `checked`, so the
override is always a second, deliberate act.

## `CacheTable.tsx`

`CacheTable({ node, servedFolders, onDelete, busy })` — one node's downloaded
weights, largest first, over `NodeStorage` and `CachedModel` from
`api/types.ts`. Three early returns come before the table: no `node.models` at
all renders nothing; `available: false` prints the node id, "not measured" and
`cache.reason` through `Verbatim`; an empty repo list prints "nothing downloaded"
and the cache path.

**Each bar is a proportion of the largest repository, not of the total.** This
is a ranking of what is worth deleting, and against a 894 GB total every bar but
the first would be invisible.

The read/write split is carried by optional props rather than a flag.
No caller passes `node` alone any more (the Models tab's read-only installed
card was replaced by its "On this cluster" view); the read-only case still
renders no actions column rather than a disabled delete.
`tabs/storage/DisksCard.tsx` passes all four, plus `bare`, which drops the
node-name header because the card's row already names the node. `inUse` is
`servedFolders?.has(m.folder) ?? false`, and a repo that is serving shows the
word `serving` in `--live` instead of a greyed button: marked, not merely
disabled, because the server refuses that delete with a 409 and the reason is
the useful half. `busy` is keyed `<node_id>/<folder>`, so only the row being
deleted says "Deleting…".

## `Copyable.tsx`

`Copyable({ text, label = 'Copy' })`, one importer:
`tabs/settings/AddNodeCard.tsx`, which uses it twice — the first-node install
command and the minted join command. New ground when it was written: nothing in
this UI copied to the clipboard before, because nothing in it was meant to be run
somewhere else. It is not the only clipboard path any more, and the other one is
the counter-example rather than a second implementation — `tabs/SetupTab.tsx`
calls bare `navigator.clipboard?.writeText` twice, for the enrollment command and
for the endpoint, with nothing under it when the API is undefined.

**The `execCommand` fallback is the path that runs in production, not the legacy
one.** The gateway binds the LAN and is served over plain HTTP, so on
`http://spark-01:8080` — the address an operator actually opens —
`navigator.clipboard` is undefined outside a secure context. `localhost` is the
one origin where the Clipboard API works, which is exactly the origin a
developer tests on and nobody deploys to. A Clipboard API that is present but
*refuses* (a permissions policy, an unfocused document) falls through rather
than reporting a failure the fallback may not have.

`legacyCopy` puts its textarea off-screen at `top: -1000px` with `opacity: 0`,
never `display: none` or `visibility: hidden`: a hidden element cannot be
selected and the copy silently does nothing. The node is removed in a `finally`.
There is no toast system in this UI, so the button reports into itself and
reverts after 2000ms, with the timer cleared on unmount. When both paths fail it
says so in `--warn` and points at the block, which is `.cmd` — `white-space:
pre`, `overflow-x: auto`, selectable by hand.

## `Panel.tsx`

`Section({ title, aside, children })` and `Disclosure({ summary, open, onToggle,
children })`. `Section` is a printed legend, a hairline, then content: an
`h2.label` baseline-aligned against an optional `aside`, an `<hr>`, and the
body. Panels here are separated by **rules rather than gaps and shadows**.

`Disclosure` is a disclosure whose trigger is a plain line of text — `border: 0`,
full width, `--ink-muted`, with a `+`/`–` glyph marked `aria-hidden` — and still
a real `<button>` carrying `aria-expanded`, so it is focusable and announced
without inventing a keyboard contract. `open` and `onToggle` are the caller's
state, never internal, so a screen decides what starts expanded and a URL could
drive it. `sidebar/PlanSection.tsx` uses it for the plan's reason — the most
important expansion in the product — and `tabs/models/AdvancedTab.tsx` for its
Engine, Speed, Memory, Context, Parallelism, API and Custom flags groups.

`Section` has no importer today. The five sidebar sections each write their own
`<section>` and `<h2>`.

## `Popover.tsx`

`Popover({ label, trigger, children })`, where `children` is a function taking
`close`. Its styles are live in `styles/derate.css` (`.popwrap`, `.pop`,
`.pop .poprow`, `.pop .popfoot`, from line 1266), and no module in `derate/core/frontend/src`
imports the component as of this reading.

Three things it deliberately is not, each recorded with its reason:

- **Not `shell/Sheet.tsx`.** That is a portalled modal with a scrim, a scroll
  lock and a focus trap, all right for a detail surface and wrong for a dropdown
  in a field row — a trap would make Tab loop inside a five-row list you are
  trying to leave.
- **Not a listbox.** The rows hold real checkboxes, so checked state is
  announced, Space toggles and Tab navigates, all for free and all correct.
  There are no arrow keys and no roving tabindex on purpose: arrow keys are a
  menu affordance and this is not a menu.
- **Not portalled.** `main` is `overflow: hidden`, so `.pop` caps at
  `max-height: 320px` with `overflow-y: auto` and anchors left rather than
  escaping the layout. The fix, if a cluster ever grows wide enough for that to
  bite, is `createPortal` plus a measured rect — which then owes
  reposition-on-scroll and on-resize, so it is not built until something needs
  it.

Dismissal is on `pointerdown`, not `click`: a press that lands on another
control should both dismiss this panel and reach that control, which a click
listener firing after the fact cannot do. Escape is handled on the wrapper
rather than on `document`, so an open Sheet's own Escape handler is never
shadowed, and it returns focus to the trigger. `onBlur` closes only when focus
leaves the wrapper entirely. `close` is handed to `children` so a row can
dismiss the panel when that is the whole gesture; a machine tick deliberately
does not, because you are usually choosing several and closing after each one
would make that four gestures.

This dismissal trio now also lives in `useDismiss.ts`, lifted out verbatim for
`Select.tsx` and `Combobox.tsx` to share (below) — `Popover.tsx` itself has not
been switched onto it. With zero importers there is no live behavior to
protect either way; doing so remains a same-risk, someday cleanup rather than
part of building the other two.

## `Select.tsx` and `Combobox.tsx`

The one on-brand look every pick-a-value control in the app renders through:
`Select` replaces a plain `<select>`, `Combobox` replaces `<input list>` +
`<datalist>`. Two files, not one component with a mode flag — the keyboard and
ARIA contract each implements is genuinely different, not just differently
skinned. Both consume `styles/derate.css`'s `.ddwrap`/`.ddtrigger`/`.ddpanel`/
`.ddopt` rules (from the block right after `.pop .popfoot`), sized to at least
the trigger's own width rather than `.pop`'s fixed 260px minimum, since the
sidebar's own column can be narrower than that.

`Select<T extends string>({ id, 'aria-label', value, options, onChange,
disabled, className, style })` is the WAI-ARIA "select-only combobox" pattern:
a real `<button role="combobox">` that keeps DOM focus for the whole
interaction — arrow keys, Home/End and letter-typeahead move
`aria-activedescendant`, never focus itself, so Tab always just leaves and
`useDismiss`'s blur handler closes the panel as a side effect, with no focus
trap to build or maintain. Arrow keys and Home/End **stage** a choice while
open (move the active row, never call `onChange`) and only Enter, Space or a
click **commits** it — Escape is therefore a pure cancel, because nothing was
written yet. Closed, though, Home/End and a typed letter commit immediately,
matching what a native `<select>` does without being opened first.
`SelectOption.label` is a plain `string`, never `ReactNode`: every call site's
label, including the one with a computed price suffix
(`tabs/models/BackendPicker.tsx`), is already just a template-literal string.

`Combobox({ id, 'aria-label', value, onChange, suggestions, placeholder,
disabled, spellCheck, autoComplete, maxVisible, className, style })` is always
plain `string` — free text with arbitrary values allowed, never a closed
union. There is no staging step: every keystroke calls `onChange` directly,
because the input already **is** the value, exactly like the `<input>` it
replaces. `aria-autocomplete="list"`, deliberately not `"both"` — `"both"`
auto-completes inline into the field and would silently mutate typed text,
which is the one thing a field promising arbitrary values must never do.
Arrow keys move the highlighted suggestion without touching what was typed;
Enter with a suggestion highlighted commits it, Enter with nothing highlighted
leaves the typed text exactly as it was. Home, End and Left/Right are left
alone on purpose — this control's trigger is a real text input, so those keys
keep their native cursor-movement meaning rather than being repurposed the way
`Select` repurposes them on its button. `maxVisible` (default 50) plus
`listNav.ts`'s `capMatches` caps a several-hundred-row suggestion list with a
footer ("N more — keep typing to narrow"), reusing `.pop .popfoot`'s visual
weight, so a large catalogue stays "a list you type into" rather than one you
scroll — the reasoning `tabs/settings/ProviderBackupPanel.tsx`'s own code
already named for the `<datalist>` this replaced.

**Why `listNav.ts` and `useDismiss.ts` are shared and the keyboard/ARIA logic
is not.** The dismissal trio is the exact same behavior, needed unmodified by
both — sharing it is deduplicating already-correct code, not inventing a
speculative abstraction. `moveActive`'s clamped index arithmetic is likewise
identical for both. But `Select` stages a choice and `Combobox` never does;
forcing the two through one shared "keyboard engine" would produce a mode-flag
component, which is the kind of abstraction this folder otherwise avoids.
Neither `listNav.ts` nor `useDismiss.ts` is itself a component, which is why
neither appears in the importer table below.

## The seam with the screens

Every consumer is a screen module, and it imports by path — there is no
`index.ts` barrel, so a grep for `components/<Name>` finds every call site.

| Component | Importers | Where |
|---|---|---|
| `Verbatim` | 22 | every surface that renders a server sentence |
| `Lamp` | 16 | roster, routing, activity, model cards, the node page |
| `Select` | 9 | appearance, models toolbar, advanced tab, node bars, voice fields, providers card, pull provider, speculative field, routing policy |
| `Readout` | 7 | dashboard aggregates and strip, roster, filesystems, chat stats, the node inspector |
| `Bars` | 8 | the roster, activity, two storage cards, the deployment inspector, containers, key detail, spend overview |
| `Panel` | 5 | plan section, models advanced tab, chat transcript, key create, providers card |
| `OverrideGate` | 2 | `tabs/models/VerdictBox.tsx`, `tabs/cluster/blocks/ModelBlock.tsx` |
| `CacheTable` | 1 | `tabs/storage/DisksCard.tsx` |
| `Combobox` | 2 | `tabs/settings/KeyField.tsx`, `tabs/settings/ProviderBackupPanel.tsx` (x2) |
| `Copyable` | 1 | `tabs/settings/AddNodeCard.tsx` |
| `Popover` | 0 | — |

The call pattern that matters is the one where the two lines come from two
different verdicts. It used to be one `SegmentBar` in the Models tab's old
verdict card; today `tabs/models/VerdictBox.tsx` keeps the two apart in its
"Why" disclosure — `Against idle hardware` with the static `fit.reason` and
`Against what is free now` with `fit_live.reason`, each through `Verbatim` —
and draws the per-node figure from `fit_live ?? fit`, so neither budget is
drawn twice and neither is hidden.

`CacheTable.tsx` is the only file here that composes its neighbours — it takes
`ProportionBar` and `Verbatim` — which is why a change to either shows up on
the Storage card as well as on its own screen.

## Things that look like details and are not

**Colour reports state, never category.** `SegmentBar` outlines the limiting
memory term instead of recolouring it, and `shade()` runs every segment through
one hue at descending weight, precisely so that the only coloured thing in the
bar is the overrun. The same three tokens carry every state in the folder, and
`styles/tokens.css` records what they cost to get right: `--live: #2F6E3A` at
5.08:1, `--warn: #7F5C14` at 5.03:1 — `#8A6318` measured 4.47 and missed AA —
`--fault: #9A3327` at 6.02:1, and `--ink-muted: #5C5851`, which replaced
`#6E6A62` after it failed AA at 4.44:1 on 12px text.

**Null and zero take different pictures, in three separate components.**
`ProportionBar` draws `null` as a dashed empty track and zero as a solid one.
`SegmentBar` draws no line and no fault region for a `null` budget, because a
missing budget is not a budget of zero. `fmt()` gives `Readout` an em dash
rather than a `0`. Any one of the three alone would leave a screen where a
measurement nobody took looks like a measurement that came back empty.

**Every graphic carries its own text.** `Lamp` and `ProportionBar` both take a
required `label` and set it as `aria-label` and `title` on a `role="img"`
element. A `SegmentBar` without `format` gives each block a `title` naming its
term and marking it `(limiting)`; with `format` it has no per-block `title` (a
slow second copy over the hover label) and is instead a `role="img"` whose
`aria-label` lists every term and size, with the hover label naming each one.
`SegmentKey` writes the same in text. A colour-only signal is not a signal.

**Width is reserved, not measured.** `Readout` takes `width` as a caller's
declaration of the widest value it expects and reserves it in `ch` up front.
Nothing here measures rendered text and resizes, which is why a 1 Hz stream does
not make the layout breathe.

**The override is two acts, and the second one is a sentence.**
`OverrideGate` renders no button until the box is ticked, and the box's label is
the claim itself. Both halves are structural: neither can be skipped by a
caller, because neither is a prop the caller can turn off.

## Failure behaviour

- **No reading.** `Readout` prints `fmt`'s em dash. Never a zero, and never a
  blank that reflows the row.
- **The stream is down but the last value is known.** `stale` greys the digits
  to `--ink-muted` and holds the reading; the matching `Lamp` goes `hollow` —
  same hue, no fill.
- **No budget was measured.** `SegmentBar` with `usable={null}` draws no line
  and no fault region. The bar still shows the breakdown; it just makes no
  claim about whether it fits.
- **No proportion was measured.** `ProportionBar` with `value={null}` draws a
  dashed empty track. Out-of-range values clamp to 0..1.
- **Nothing was rejected.** `VerbatimList` returns `null` rather than an empty
  list.
- **The node never measured its cache.** `CacheTable` prints "not measured" and
  the server's own reason through `Verbatim`; an empty cache prints "nothing
  downloaded" and the path. Neither is an error state.
- **The repo is being served.** The delete button is replaced by the word
  `serving`, because the server would answer 409 and the reason is what the
  operator needs.
- **The clipboard is unavailable or refuses.** Fall through to `execCommand`;
  if that fails too, a `--warn` line says so and points at the block, which is
  selectable and scrollable by hand. Unmounting mid-report clears the timer.
- **A press lands outside an open `Popover`, `Select` or `Combobox`.**
  `pointerdown` closes it and the press still reaches its target. Escape
  closes it and returns focus to the trigger; focus leaving the wrapper closes
  it too — the same `useDismiss.ts` behavior, shared by all three.
- **A `Combobox` matches nothing.** A non-empty, unmatched query shows one
  muted, non-interactive row rather than silently collapsing to an empty
  panel — a missing match is shown as missing, the same rule `Readout`,
  `SegmentBar` and `ProportionBar` already apply to a missing reading.

## Deliberately not built

**A portal for `Popover`.** `createPortal` plus a measured rect would escape
`main`'s `overflow: hidden` — and would then owe reposition-on-scroll and
on-resize. The bounded `max-height: 320px` panel is the answer until a cluster
is wide enough to need the other one.

**Arrow keys and a roving tabindex.** The panel's rows are native checkboxes, so
Space toggles and Tab navigates correctly with no code. Adding arrow keys would
mean re-implementing what the native control already does properly, and would
claim to be a menu.

**A focus trap outside `shell/Sheet.tsx`.** Right for a modal detail surface,
wrong for a dropdown in a field row.

**A toast system.** `Copyable` reports into its own button and reverts after two
seconds. One consumer does not justify a global surface.

**A third colour region in `SegmentBar`.** Repainting past the ceiling as well
as past the live line would put three colour regions in a bar whose whole thesis
is that colour reports state rather than category, and two rules of equal weight
read as a range rather than as a measurement and its context.

**Multi-select, per-option `disabled`, and a portal for `Select`/`Combobox`.**
No call site needs any of the three: every current use picks exactly one
value, no option is individually disabled (`BackendPicker` disables the whole
control, not one row), and `main`/`aside` are both `overflow: hidden` for the
same reason `Popover` stays unportalled. All three are small, additive changes
whenever a call site actually needs one.

**Virtualizing `Combobox`'s suggestion list.** A render cap (`maxVisible`,
default 50) plus a "N more" footer was chosen instead, because "several
hundred options" — the case this was built for — doesn't need real windowing,
only a ceiling on how much of the list ever mounts.

**A muted variant of `Verbatim`.** `size` changes scale and nothing else. A
server sentence set at `unit` size is still content, and giving it the `.unit`
colour would have made it look like chrome at exactly the moments it matters
most.

## On a phone

Six of these exist for the 760px layout and draw what they always did, or
nothing, above it.

What each is for and when to use it is in `.omp/design/DESIGN.md`. What only the
code needs:

- **`FilterSelect`** (in `Filters.tsx`) is a named choice in a filter row.
- **`StackTable`** copies each column's heading onto its cells as `data-label`
  and spells out the table roles, which `display: block` would otherwise take
  away from a screen reader. A name/value table is already
  two columns and stays a plain `<table>`; a table read DOWN its columns
  (benchmarks, quantizations) is a `.pintable`, which scrolls sideways with its
  first column held still.
- **`PhoneNote verbatim`** is for a sentence the planner or the fit gate wrote.
