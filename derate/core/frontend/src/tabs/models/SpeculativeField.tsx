import { PhoneNote } from '../../components/PhoneNote'
import { useEffect, useId, useRef, useState } from 'react'
import type {
  SpeculativeHead,
  SpeculativeHeads,
  SpeculativeMeasurement,
  SpeculativeOption,
} from '../../api/types'
import { useBackend } from '../../state/backend'
import { Verbatim } from '../../components/Verbatim'
import { relativeTime } from '../../format'
import type { SpecRef } from './launchRequest'
import { ownerOf } from './owner'
import { gib } from './verdictView'
import { OwnerMark, useAvatars } from './OwnerMark'
import {
  EXTERNAL,
  HEAD_TOKENS,
  chipValue,
  clampTokens,
  describes,
  enableTarget,
  filterHeads,
  headInUse,
  headLabel,
  markOwner,
  methodChips,
  methodChoice,
  orderHeads,
  refFor,
  headMultiple,
  speedup,
} from './speculative'

/** The speculative control: whether to speculate, with what, and how many tokens.
 *
 *  Nothing here computes anything. Which methods this checkpoint offers, what
 *  each one costs, how many tokens it may draft and whether it can be launched
 *  at all are decided by `resolver/speculators.py` and arrive on
 *  `PlanResponse.speculative_options`; which published head is worth using
 *  comes from `GET /api/models/speculative-heads`. Picking one writes
 *  the session's `spec` and the panel replans, so the verdict, the memory bars and
 *  the refusal beside this field are all a real answer to the question this
 *  field asks -- not a client-side annotation of an answer to a different one.
 *
 *  **The checkbox is unticked on arrival even when there is a recommendation.**
 *  Enabling costs memory the fit gate then charges, and a model that fits today
 *  can stop fitting -- so the estimate is shown beside the box rather than
 *  applied for you. Auto-recommend, not auto-enable.
 */
export function SpeculativeField({
  options,
  optionsFrom,
  resets = 0,
  chosen,
  onChoose,
  modelId,
}: {
  options: SpeculativeOption[]
  /** Where `options` came from: this plan, the last plan that answered (this
   *  one was refused), or nowhere yet. Only `plan` may be read as "this
   *  checkpoint carries nothing". */
  optionsFrom: 'plan' | 'last-plan' | 'none'
  /** Bumped by Reset. The picker's "a head I will name" mode is its own
   *  state, and a reset from nothing to nothing would not otherwise end it. */
  resets?: number
  chosen: SpecRef | null
  onChoose: (spec: SpecRef | null) => void
  /** The model heads are searched FOR. Absent, nothing is scanned — there is
   *  nothing to search against. */
  modelId?: string
}) {
  const scan = useHeadScan(modelId)
  const uid = useId()
  // Once for the whole field. `OwnerMark` never subscribes itself --
  // see the note on `useAvatars`.
  useAvatars()

  // Always rendered, with nothing chosen and nothing on offer too. This is
  // where a speculative choice is turned OFF, and a refused plan used to
  // unmount it -- an override with only the address bar to undo it.
  const suggested = scan.found?.recommended_head ?? null
  // What ticking the box applies: the hub's pick, else the checkpoint's own
  // module. A live selection wins over both in what the row describes.
  const target = enableTarget(options, suggested)
  // A named head's row comes only from a plan that answered for THIS choice:
  // the last plan's head row is some other head's, or none.
  const active = chosen?.model && optionsFrom !== 'plan' ? null : describes(options, chosen)

  return (
    <div style={{ marginTop: 'var(--space-12)' }}>
      <label
        htmlFor={`${uid}-on`}
        style={{ display: 'flex', alignItems: 'baseline', gap: 'var(--space-6)' }}
      >
        <input
          id={`${uid}-on`}
          type="checkbox"
          checked={chosen !== null}
          disabled={chosen === null && !target}
          onChange={(e) => {
            if (!e.target.checked) return onChoose(null)
            if (target) onChoose(target.spec)
          }}
        />
        <span className="label">Speculative decoding</span>
        <Estimate
          head={chosen ? null : (target?.head ?? null)}
          busy={scan.busy}
        />
      </label>

      {chosen ? (
        <Chosen
          chosen={chosen}
          option={active}
          onTokens={(n) => onChoose({ ...chosen, tokens: n })}
        />
      ) : target?.head ? (
        <Describe head={target.head} />
      ) : target?.option ? (
        <DescribeOption option={target.option} />
      ) : null}

      {scan.found?.ngram_note ? (
        <div style={{ margin: 'var(--space-4) 0 0 var(--space-22)' }}>
          <Verbatim text={scan.found.ngram_note} size="unit" />
        </div>
      ) : null}

      {optionsFrom === 'last-plan' ? (
        <p className="unit" style={{ margin: 'var(--space-6) 0 0' }}>
          These are what the last plan that answered offered; this one was refused.
        </p>
      ) : null}
      <Methods
        key={resets}
        options={options}
        listed={optionsFrom !== 'none'}
        chosen={chosen}
        onChoose={onChoose}
        scan={scan}
      />
      {scan.error ? <Verbatim text={scan.error} size="unit" /> : null}

      {scan.scannable ? (
        <details style={{ marginTop: 'var(--space-8)' }}>
          <summary className="unit" style={{ cursor: 'pointer' }}>
            Published draft heads
          </summary>
          <HeadBrowser scan={scan} chosen={chosen} onPick={(head) => onChoose(refFor(head))} />
        </details>
      ) : null}

      {active ? (
        <>
          <p
            className="label"
            style={{
              margin: 'var(--space-6) 0 0',
              fontWeight: 400,
              whiteSpace: 'pre-wrap',
              color: active.launchable ? undefined : 'var(--warn)',
            }}
          >
            {active.note}
          </p>
          <Measured rows={active.measured ?? []} />
        </>
      ) : chosen === null && !target ? (
        <p className="unit" style={{ margin: 'var(--space-6) 0 0' }}>
          {nothingToEnable(optionsFrom, scan)}
          Speculation drafts several tokens per step and verifies them in one
          pass. It costs memory the fit gate charges above, and it only pays off
          when the drafts are accepted — which is a property of the workload,
          not of the model.
        </p>
      ) : null}
    </div>
  )
}

/** Why the box has nothing to switch on, in only what is known. A plan that
 *  has not answered has not said what the checkpoint carries, and a scan that
 *  failed or never ran has not said what the hub publishes; neither is "none".
 */
function nothingToEnable(optionsFrom: 'plan' | 'last-plan' | 'none', scan: HeadScan): string {
  const parts: string[] = []
  if (optionsFrom === 'none') parts.push('The plan has not listed this checkpoint’s draft modules yet.')
  else if (optionsFrom === 'plan') parts.push('This checkpoint carries no draft module the fit gate can price.')
  if (scan.found && !scan.found.recommended_head) parts.push('No published head was recommended for it.')
  else if (!scan.scannable) parts.push('It has no hub repository to search for a head.')
  if (parts.length === 0) return ''
  return `${parts.join(' ')} Pick a method or name a head above. `
}

/** `up to 6.1x at n=8`, or what somebody measured, or nothing at all.
 *
 *  A multiple and never a tok/s — see `speculative.ts::speedup` for why, and
 *  for the contradiction it fixes. The k is named because the figure is the
 *  head's ceiling at its OWN maximum, which is the k the server ranked it on;
 *  lowering n below that lowers the ceiling, and the card recomputes it
 *  properly rather than this putting a second copy of `speculative_overhead`
 *  into TypeScript.
 *
 *  A measurement displaces the ceiling when there is one, and is stated
 *  against its own recorded baseline for the same reason — a sweep's tok/s is
 *  about the machine it ran on.
 */
function Estimate({
  head,
  busy,
}: {
  head: SpeculativeHead | null
  busy: boolean
}) {
  if (busy) return <span className="unit">looking for draft heads…</span>
  if (!head) return null
  const best = head.measured?.[0]
  const measured = best ? speedup(best.best_tps, best.baseline_tps) : null
  const ceiling = headMultiple(head)
  if (measured) {
    return (
      <span className="unit" style={{ marginLeft: 'auto' }}>
        {`${measured.toFixed(1)}x measured on ${best!.workload}`}
      </span>
    )
  }
  if (!ceiling) return null
  return (
    <span className="unit" style={{ marginLeft: 'auto' }}>
      {`up to ${ceiling.toFixed(1)}x at n=${head.max_tokens}`}
    </span>
  )
}

/** Where an option came from, in the words that fit what it actually is.
 *
 *  `declared_by` is a CONFIG KEY for a method the checkpoint declares
 *  (`num_nextn_predict_layers`) and an ARCHITECTURE CLASS for a published head
 *  (`LlamaForCausalLMEagle3`). One phrasing cannot serve both: "declared by
 *  LlamaForCausalLMEagle3" names no key and reads as though a config held it.
 */
function declaredBy(source?: string, key?: string): string {
  if (!key) return ''
  return source === 'head' ? ` · ${key}` : ` · declared by ${key}`
}

/** Which head, which method, and where it came from. */
function Describe({ head }: { head: SpeculativeHead }) {
  return (
    <p className="unit" style={{ margin: 'var(--space-2) 0 0 var(--space-22)' }}>
      <OwnerMark owner={markOwner(head)} variant="inline" />{' '}
      <span className="mono" style={{ wordBreak: 'break-all' }}>
        {head.model_id}
      </span>
      {` · ${head.method}`}
      {head.draft_bytes ? ` · ${gib(head.draft_bytes)}` : ''}
      {declaredBy(head.source, head.declared_by)}
    </p>
  )
}

/** The checkpoint's own module, before it is switched on. */
function DescribeOption({ option }: { option: SpeculativeOption }) {
  return (
    <p className="unit" style={{ margin: 'var(--space-2) 0 0 var(--space-22)' }}>
      <span className="mono">{option.method}</span>
      {` · drafts ${option.default_tokens}`}
      {option.draft_bytes ? ` · ${gib(option.draft_bytes)}` : ''}
      {declaredBy(option.source, option.declared_by)}
    </p>
  )
}

/** What is actually selected, plus the one number the operator can turn.
 *
 *  `n` is the drafted tokens per step -- `--speculative-config`'s
 *  `num_speculative_tokens`. It is bounded above by what the source of the
 *  option says it can draft: an MTP checkpoint carries a fixed number of heads
 *  and drafting past them means looping one, which is a claim about the runtime
 *  that nothing here has verified.
 */
function Chosen({
  chosen,
  option,
  onTokens,
}: {
  chosen: SpecRef
  option: SpeculativeOption | null
  onTokens: (n: number) => void
}) {
  const max = option?.max_tokens ?? 0
  const uid = useId()
  return (
    <div style={{ margin: 'var(--space-2) 0 0 var(--space-22)' }}>
      <p className="unit" style={{ margin: 0 }}>
        {chosen.model ? (
          <>
            <OwnerMark owner={ownerOf(chosen.model)} variant="inline" />{' '}
            <span className="mono" style={{ wordBreak: 'break-all' }}>
              {chosen.model}
            </span>
          </>
        ) : (
          <span className="mono">{chosen.method}</span>
        )}
        {/* A typed head's method is a placeholder until the coordinator reads
            the real one off the head; say so rather than show the guess. */}
        {chosen.model ? ` · ${option ? option.method : 'method read from the head when a plan answers'}` : ''}
        {option?.draft_bytes
          ? ` · ${gib(option.draft_bytes)}`
          : ''}
        {declaredBy(option?.source, option?.declared_by)}
      </p>
      <label
        htmlFor={`${uid}-n`}
        style={{ display: 'flex', alignItems: 'baseline', gap: 'var(--space-6)', marginTop: 'var(--space-4)' }}
      >
        <span className="unit">draft</span>
        <input
          id={`${uid}-n`}
          className="mono"
          type="number"
          min={1}
          max={max || undefined}
          value={chosen.tokens}
          style={{ width: 64 }}
          onChange={(e) => {
            const n = Number(e.target.value)
            if (!Number.isFinite(n)) return
            onTokens(clampTokens(n, max))
          }}
        />
        <span className="unit">
          tokens per step{max ? ` (max ${max})` : ''}
        </span>
      </label>
    </div>
  )
}

/** The method picker, shown rather than folded: off, what the checkpoint
 *  carries (MTP, and DSpark explaining why it cannot be priced), ngram, one
 *  chip per hub-recommended head family (DFlash for Qwen4), and a field for a
 *  repository nobody has heard of. Each turns speculation on or off in one
 *  click. Which method a named head loads is still read off the head by the
 *  coordinator, never chosen here.
 */
function Methods({
  options,
  listed,
  chosen,
  onChoose,
  scan,
}: {
  options: SpeculativeOption[]
  listed: boolean
  chosen: SpecRef | null
  onChoose: (spec: SpecRef | null) => void
  scan: HeadScan
}) {
  // "External" is a mode, not a method: once the coordinator answers it comes
  // back as `eagle3`/`dspark`/`mtp` -- whatever the head declared -- so the
  // picker has to stay on the external row while a head is named, rather than
  // jumping to whichever method the answer turned out to be.
  //
  // Local state, and that is a fix rather than a shortcut: picking the
  // external row before typing anything is not a request (see `methodChoice`),
  // so nothing outside this control can remember it.
  const [externalMode, setExternalMode] = useState(chosen?.model != null)
  // Any change of selection from OUTSIDE the chips (the checkbox, Reset, a
  // loaded profile) ends the mode, or the group would read "a head I will
  // name" while MTP is what goes out. A chip click that empties the
  // selection on its way into the mode marks itself so this does not undo it.
  const entering = useRef(false)
  useEffect(() => {
    if (entering.current) entering.current = false
    else setExternalMode(chosen?.model != null)
  }, [chosen])
  const heads = scan.found?.heads ?? []
  const chips = methodChips(options, heads, chosen, listed)
  const value = chipValue(chosen, externalMode, chips)
  const chosenNote = chips.find((c) => c.value === value)?.option?.note ?? null

  return (
    <>
      <div className="chips mdl-specchips" role="radiogroup" aria-label="Method" style={{ marginTop: 'var(--space-8)' }}>
        {chips.map((c) => {
          const method = c.option?.method
          const n = method ? heads.filter((h) => h.method === method).length : 0
          return (
            <button
              key={c.value || 'off'}
              type="button"
              role="radio"
              aria-checked={value === c.value || (c.blocked && value === method)}
              aria-disabled={c.blocked || undefined}
              title={c.blocked ? c.option?.note : c.head?.model_id}
              onClick={() => {
                // Both halves come from one place, and they are independent: a
                // mode is not a request. See `methodChoice`, and the two times
                // this control destroyed itself before it was.
                const { spec, external: mode } = methodChoice(c.value, options, heads)
                setExternalMode(mode)
                entering.current = mode && chosen !== null
                onChoose(spec)
              }}
            >
              {c.label}
              {n > 0 ? ` · ${n}` : ''}
            </button>
          )
        })}
      </div>
      {chips.map((c) => (
        <PhoneNote key={c.value || 'off'} text={c.blocked && c.option?.note && `${c.label}: ${c.option.note}`} verbatim />
      ))}
      {chosenNote ? <Verbatim text={chosenNote} size="unit" /> : null}
      {value === EXTERNAL ? (
        <HeadField
          key={chosen?.model ?? ''}
          value={chosen?.model ?? ''}
          onCommit={(repo) =>
            onChoose(
              repo
                ? {
                    // Only a head's own method and n carry over; MTP's do not
                    // belong to a head. The coordinator reads the method off it.
                    method: chosen?.model ? chosen.method : 'eagle3',
                    tokens: chosen?.model ? chosen.tokens : HEAD_TOKENS,
                    model: repo,
                  }
                : null,
            )
          }
        />
      ) : null}
    </>
  )
}

/** The head's repository id, committed on blur or Enter rather than per key.
 *
 *  Per-keystroke would put every prefix of a repository name into the address
 *  bar and fire a hub resolution for each -- and a half-typed id is not a
 *  question the coordinator can answer, only one it can refuse. Local state
 *  until committed, so the URL carries repositories somebody meant.
 */
function HeadField({
  value,
  onCommit,
}: {
  value: string
  onCommit: (repo: string) => void
}) {
  const [text, setText] = useState(value)
  const uid = useId()
  return (
    <div className="fld" style={{ maxWidth: 320, marginTop: 'var(--space-8)' }}>
      <label htmlFor={`${uid}-head`}>Draft head repository</label>
      <input
        id={`${uid}-head`}
        className="mono"
        type="text"
        placeholder="AngelSlim/Qwen3-4B_eagle3"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => onCommit(text.trim())}
        onKeyDown={(e) => {
          if (e.key === 'Enter') onCommit(text.trim())
        }}
      />
    </div>
  )
}

/** What a sweep actually measured, one row per workload.
 *
 *  Renders nothing when nobody has run `python3 -m tests.spec_sweep` for this
 *  model on this hardware, which is the ordinary case — and the range above
 *  stays either way. A measurement narrows the range for the workload it was
 *  taken on; it does not replace it, because the range is still what is true
 *  for a workload nobody measured.
 *
 *  Every workload that matched is shown. Reducing three to one would mean
 *  picking a number, and the whole reason there are three is that the answer
 *  differs between them by more than the feature is worth.
 */
function Measured({ rows }: { rows: SpeculativeMeasurement[] }) {
  if (rows.length === 0) return null
  return (
    <div style={{ display: 'grid', gap: 'var(--space-2)', marginTop: 'var(--space-6)' }}>
      <div className="unit">measured here</div>
      {rows.map((row) => {
        const speedup = row.baseline_tps > 0 ? row.best_tps / row.baseline_tps : null
        return (
          <p
            key={`${row.workload}-${row.measured_at}`}
            className="label"
            style={{ margin: 0, fontWeight: 400, whiteSpace: 'pre-wrap' }}
          >
            <span className="mono">{row.workload}</span>
            {': '}
            {row.best_tps.toFixed(0)} tok/s at k={row.best_k}
            {speedup ? ` (${speedup.toFixed(2)}x)` : ''}
            {row.mean_acceptance != null
              ? `, acceptance ${row.mean_acceptance.toFixed(2)}`
              : ''}
            {' — '}
            {new Date(row.measured_at * 1000).toISOString().slice(0, 10)} on{' '}
            {row.gpu_name || 'this hardware'}. Your workload may differ; the
            range above still bounds it.
          </p>
        )
      })}
    </div>
  )
}

interface HeadScan {
  found: SpeculativeHeads | null
  busy: boolean
  error: string | null
  /** Whether there is a hub repository to search at all. */
  scannable: boolean
  rescan: () => void
}

/** The scan, on mount rather than behind a button.
 *
 *  That is only defensible because the server writes the answer down keyed by
 *  the model and the image version: a model is scanned ONCE, not once per view,
 *  and every view afterwards is a file read. Before that store existed this had
 *  to be a button, because a dozen hub searches plus a resolve per candidate is
 *  not something to do because somebody opened a panel.
 *
 *  Guarded on the id containing a `/`: a provider model or a local directory
 *  has no hub repository to search against, and asking would be a refusal on
 *  every keystroke of a screen that never wanted one.
 */
function useHeadScan(modelId?: string): HeadScan {
  const { backend } = useBackend()
  const [found, setFound] = useState<SpeculativeHeads | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const scannable = !!modelId && modelId.includes('/')

  useEffect(() => {
    if (!scannable || !modelId) {
      setFound(null)
      return
    }
    let live = true
    setBusy(true)
    setError(null)
    setFound(null)
    backend
      .speculativeHeads(modelId)
      .then((r) => live && setFound(r))
      .catch((e: unknown) => {
        if (live) setError(e instanceof Error ? e.message : String(e))
      })
      .finally(() => {
        if (live) setBusy(false)
      })
    // `live` is the whole reason this is not a bare promise: switching models
    // fast enough leaves two scans in flight, and the slower one — for the
    // model you have already left — would otherwise land last and win.
    return () => {
      live = false
    }
  }, [backend, modelId, scannable])

  return {
    found,
    busy,
    error,
    scannable,
    rescan: () => {
      if (!modelId || !scannable) return
      setBusy(true)
      setError(null)
      backend
        .speculativeHeads(modelId, { refresh: true })
        .then(setFound)
        .catch((e: unknown) =>
          setError(e instanceof Error ? e.message : String(e)),
        )
        .finally(() => setBusy(false))
    },
  }
}

/** What the hub publishes for this model, ranked.
 *
 *  Recommendations are marked and sorted first. They are one head per METHOD
 *  FAMILY rather than the top of the ranking, because the ranking is a ceiling
 *  and within a family it ties: nine EAGLE3 checkpoints of one training run
 *  score identically. The server's own `caveat` says so and is rendered
 *  verbatim underneath, because a ceiling read as a prediction is the one way
 *  this screen could mislead.
 */
function HeadBrowser({
  scan,
  chosen,
  onPick,
}: {
  scan: HeadScan
  chosen: SpecRef | null
  onPick: (head: SpeculativeHead) => void
}) {
  // The one list of published heads, with its own filter: a second search box
  // with its own fetch and its own "in use" used to sit below this one.
  const [needle, setNeedle] = useState('')
  const uid = useId()
  // A failed scan is said beside the chips, outside this fold, where it is
  // seen without opening anything.
  const { found, busy, error, rescan } = scan
  if (error) return null
  if (!found) {
    return (
      <p className="unit" style={{ margin: 'var(--space-6) 0 0' }}>
        {busy ? 'Searching the hub…' : 'Nothing has been scanned for this model.'}
      </p>
    )
  }
  if (found.note || found.heads.length === 0) {
    return (
      <p className="unit" style={{ margin: 'var(--space-6) 0 0' }}>
        {found.note ?? `Nothing published for ${found.model_id} that this runtime can load.`}
        {found.rejected_total
          ? ` ${found.rejected_total} candidate(s) were found and refused.`
          : ''}
      </p>
    )
  }

  const ordered = filterHeads(orderHeads(found.heads), needle)
  const tail = found.model_id.split('/').pop() ?? found.model_id
  return (
    <div style={{ marginTop: 'var(--space-8)', display: 'grid', gap: 'var(--space-4)' }}>
      <div className="fld">
        <label htmlFor={`${uid}-find`}>Find a draft head</label>
        <input
          id={`${uid}-find`}
          className="mono"
          type="search"
          spellCheck={false}
          placeholder="repository or method, e.g. eagle3"
          value={needle}
          onChange={(e) => setNeedle(e.target.value)}
        />
      </div>
      <div className="unit">
        {found.heads.length} usable
        {found.rejected_total ? `, ${found.rejected_total} refused` : ''}
        {' · ranked by ceiling, against one another'}
        {/* A stored scan is served instantly and can be a week old, so it says
            how old. `Rescan the hub` below is what acts on that. */}
        {found.scanned_at ? ` · scanned ${relativeTime(found.scanned_at)}` : ''}
      </div>
      <div
        role="listbox"
        aria-label="Published draft heads"
        style={{
          display: 'grid',
          maxHeight: 220,
          overflowY: 'auto',
          border: '1px solid var(--rule)',
          borderRadius: 'var(--radius)',
        }}
      >
        {ordered.map((head) => (
          <button
            key={`${head.model_id}:${head.method}`}
            className="nboard-row"
            role="option"
            aria-selected={headInUse(head, chosen)}
            style={{
              display: 'flex',
              alignItems: 'baseline',
              gap: 'var(--space-8)',
              textAlign: 'left',
              border: 0,
              flexWrap: 'wrap',
            }}
            onClick={() => onPick(head)}
          >
            {head.recommended ? <span className="pill">try this</span> : null}
            {/* `markOwner`, not `ownerOf`: ngram's row carries the TARGET's
                id, so the plain split would badge a string-matching heuristic
                with Qwen's logo. */}
            <OwnerMark owner={markOwner(head)} variant="inline" reserve />
            <span className="mono" style={{ wordBreak: 'break-all' }}>
              {headLabel(head)}
            </span>
            {head.source === 'method' ? null : (
              <span className="unit">{head.method}</span>
            )}
            <span className="num">
              {head.draft_bytes ? gib(head.draft_bytes) : '—'}
            </span>
            <span className="unit">
              {(() => {
                const x = headMultiple(head)
                return x ? `up to ${x.toFixed(1)}x` : '—'
              })()}
            </span>
          </button>
        ))}
      </div>
      {needle.trim() ? (
        <p className="unit" style={{ margin: 0 }}>
          {ordered.length ? `${ordered.length} of ${found.heads.length} heads match · ` : 'No published head matches that. '}
          <a
            href={`https://huggingface.co/models?search=${encodeURIComponent(tail)}`}
            target="_blank"
            rel="noreferrer"
          >
            Search all of Hugging Face
          </a>
        </p>
      ) : null}
      {found.caveat ? <Verbatim text={found.caveat} size="label" /> : null}
      <Refused rows={found.rejected ?? []} total={found.rejected_total ?? 0} />
      <button className="ghost" disabled={busy} onClick={rescan}>
        {busy ? 'Searching the hub…' : 'Rescan the hub'}
      </button>
    </div>
  )
}


/** Why the candidates that did not make the list did not make it.
 *
 *  The server has always sent these WITH their reasons and the screen showed
 *  only a count — and the count is the one thing the reasons cannot be
 *  reconstructed from. "The runtime image does not register
 *  `Eagle3DraftModel`" tells an operator to pull a newer image; "expects a
 *  248320-token vocabulary" tells them they found a head for the next
 *  generation of the model. A bare `16 refused` tells them nothing and reads
 *  as though the hub is mostly junk.
 *
 *  Folded away, because on a good model this is longer than the list it
 *  explains. Verbatim inside, because these are resolver refusal strings and
 *  those are the product.
 */
function Refused({
  rows,
  total,
}: {
  rows: { model_id: string; reason: string }[]
  total: number
}) {
  if (rows.length === 0) return null
  return (
    <details>
      <summary className="unit" style={{ cursor: 'pointer' }}>
        why {total} {total === 1 ? 'was' : 'were'} refused
      </summary>
      <div style={{ display: 'grid', gap: 'var(--space-4)', marginTop: 'var(--space-4)' }}>
        {rows.map((row) => (
          <p key={row.model_id} className="unit" style={{ margin: 0 }}>
            <span className="mono" style={{ wordBreak: 'break-all' }}>
              {row.model_id}
            </span>
            {' — '}
            {row.reason}
          </p>
        ))}
        {/* The endpoint caps the list it sends. Saying so beats a list that
            silently stops -- a truncated set read as complete is how somebody
            concludes a head is fine when it was simply never shown. */}
        {total > rows.length ? (
          <p className="unit" style={{ margin: 0 }}>
            …and {total - rows.length} more not listed.
          </p>
        ) : null}
      </div>
    </details>
  )
}
