import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { Icon } from '../../components/Icon'
import { Lamp } from '../../components/Lamp'
import { Hits } from './Hits'
import { OwnerMark, useAvatars } from './OwnerMark'
import { ownerOf } from './owner'
import { joinBar, parseQuery, splitBar, withoutChip } from './query'
import { usePhone } from '../../state/usePhone'
import { suggest, type SuggestContext, type Suggestion, type SuggestionSection } from './suggest'
import type { ListView } from './views'

export interface SearchBoxProps {
  query: string
  onQuery(q: string): void
  /** What the suggestions are worked out from. */
  context: SuggestContext
  /** A search that was used, not merely typed. */
  onSearched(q: string): void
  view: ListView
  onOpen(modelId: string, quant: string | null, fromLink: boolean): void
}

/** The box in the bar: finished filters as chips, the words being typed, and
 *  the list of suggestions under it.
 *
 *  The suggestions are data from `suggest.ts`; this component only moves an
 *  active index across them and applies what was chosen. Choosing a filter
 *  rewrites the box and keeps focus, because a filter is half a question;
 *  choosing a model opens it, because that is a whole one. */
export function SearchBox({ query, onQuery, context, onSearched, view, onOpen }: SearchBoxProps) {
  const phone = usePhone()
  const inputRef = useRef<HTMLInputElement>(null)
  const blurTimer = useRef<number | null>(null)
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)

  useAvatars()
  const sections = useMemo(() => suggest(query, context), [query, context])
  const flat = useMemo(() => sections.flatMap((s) => s.items), [sections])
  const shown = open && sections.length > 0
  // Where the caret is in `query` while a filter is being typed there.
  const [at, setAt] = useState<number | null>(null)
  const bar = useMemo(() => splitBar(query, at), [query, at])

  // Finishing a filter in front of other words takes it out of the box, and a
  // controlled input whose value changes under it drops the caret at the end.
  const caret = useRef<number | null>(null)
  useLayoutEffect(() => {
    if (caret.current == null) return
    inputRef.current?.setSelectionRange(caret.current, caret.current)
    caret.current = null
  }, [query])

  // "/" goes to the bar from anywhere on the page, unless it is being typed
  // into something or a dialog is in front.
  useEffect(() => {
    const onSlash = (e: globalThis.KeyboardEvent) => {
      if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return
      const at = e.target instanceof HTMLElement ? e.target : null
      if (at?.isContentEditable || at?.closest('input, textarea, select, [role="menu"]')) return
      if (document.querySelector('[aria-modal="true"], dialog[open]')) return
      e.preventDefault()
      inputRef.current?.focus()
    }
    document.addEventListener('keydown', onSlash)
    return () => document.removeEventListener('keydown', onSlash)
  }, [])

  const apply = (item: Suggestion) => {
    setAt(null)
    if (item.action.type === 'query') {
      onQuery(item.action.query)
      setActive(-1)
      setOpen(true)
      inputRef.current?.focus()
      return
    }
    onSearched(query)
    // The model covers the list there, and closing it hands focus back: to the
    // page, not to a box that answers by opening its suggestions again.
    if (phone) inputRef.current?.blur()
    onOpen(item.action.modelId, item.action.quant, item.kind === 'link')
    setOpen(false)
    setActive(-1)
  }

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (!flat.length) return
      e.preventDefault()
      setOpen(true)
      const step = e.key === 'ArrowDown' ? 1 : -1
      setActive((i) => (i < 0 && step < 0 ? flat.length - 1 : (i + step + flat.length) % flat.length))
      return
    }
    if (e.key === 'Escape') {
      if (open) {
        e.preventDefault()
        setOpen(false)
        setActive(-1)
      }
      return
    }
    if (e.key === 'Enter') {
      const item = shown && active >= 0 ? flat[active] : undefined
      if (item) {
        e.preventDefault()
        apply(item)
        return
      }
      // A pasted link is a whole request on its own: Enter opens it whether
      // or not the list was showing it.
      if (parseQuery(query).link) {
        const link = flat.find((s) => s.kind === 'link')
        if (link) {
          e.preventDefault()
          apply(link)
        }
        return
      }
      // A filter typed to the end is finished by Enter as it is by a space.
      if (!/\s$/.test(bar.text)) onQuery(`${query} `)
      onSearched(query)
      return
    }
    if (e.key === 'Backspace' && !bar.text && bar.tokens.length) {
      e.preventDefault()
      onQuery(joinBar(bar.tokens.slice(0, -1), ''))
      return
    }
    if (e.key === 'Tab' && shown) {
      const first = flat.find((s) => s.kind === 'filter')
      if (first) {
        e.preventDefault()
        apply(first)
      }
    }
  }

  return (
    <div className="mdl-search-box">
      <span className="mdl-search-icon">
        <Icon name="search" size={14} decorative />
      </span>
      <div className="mdl-search-text">
        {bar.chips.map((c) => (
          <span key={c.key} className="mdl-filter-chip">
            {c.label}
            <button
              type="button"
              className="mdl-filter-remove"
              aria-label={`Remove filter ${c.label}`}
              onClick={() => {
                onQuery(withoutChip(query, c.key))
                inputRef.current?.focus()
              }}
            >
              <Icon name="close" size={12} decorative />
            </button>
          </span>
        ))}
        <input
          ref={inputRef}
          className="mdl-search-input"
          role="combobox"
          aria-label="Search models"
          aria-keyshortcuts="/"
          aria-controls="mdl-suggest"
          aria-expanded={shown}
          aria-autocomplete="list"
          aria-activedescendant={shown && active >= 0 ? `mdl-suggest-${active}` : undefined}
          spellCheck={false}
          // The browser's own remembered-entries list opened over the
          // suggestions and filled the box with an old query.
          autoComplete="off"
          value={bar.text}
          placeholder={
            bar.chips.length
              ? ''
              : phone
                ? 'Search, or paste a link'
                : view === 'hub'
                ? 'Search Hugging Face, or paste a link'
                : 'Search models, or paste a huggingface.co link'
          }
          onChange={(e) => {
            const { value, selectionStart } = e.target
            const upTo = selectionStart ?? value.length
            const before = joinBar(bar.tokens, value.slice(0, upTo))
            const next = splitBar(joinBar(bar.tokens, value), before.length)
            const left = splitBar(before, before.length).text.length
            if (next.text !== value) caret.current = left
            const query = joinBar(next.tokens, next.text)
            setAt(query.length - next.text.length + left)
            onQuery(query)
            setOpen(true)
            setActive(-1)
          }}
          onFocus={() => {
            if (blurTimer.current != null) window.clearTimeout(blurTimer.current)
            setOpen(true)
          }}
          onBlur={() => {
            setAt(null)
            // Late, so a click on an item lands before the list goes.
            blurTimer.current = window.setTimeout(() => {
              setOpen(false)
              setActive(-1)
            }, 120)
          }}
          onSelect={(e) => {
            // Moving off a half-typed filter finishes it.
            if (at != null) setAt(query.length - bar.text.length + (e.currentTarget.selectionStart ?? 0))
          }}
          onKeyDown={onKeyDown}
        />
      </div>
      {query ? (
        <button
          type="button"
          className="mdl-search-clear"
          aria-label="Clear search"
          onClick={() => {
            onQuery('')
            inputRef.current?.focus()
          }}
        >
          <Icon name="close" size={12} decorative />
        </button>
      ) : (
        <kbd className="mdl-slash" aria-hidden="true" title="Press / to search">
          /
        </kbd>
      )}

      {shown ? (
        <SuggestionList sections={sections} active={active} onActive={setActive} onPick={apply} />
      ) : null}
    </div>
  )
}

/** The suggestions, hung from the bar. The keyboard stays in the box, which
 *  names the active one. */
function SuggestionList({
  sections,
  active,
  onActive,
  onPick,
}: {
  sections: SuggestionSection[]
  active: number
  onActive(i: number): void
  onPick(item: Suggestion): void
}) {
  let index = -1
  return (
    <div id="mdl-suggest" role="listbox" aria-label="Suggestions" className="mdl-bar-panel mdl-suggest">
      {sections.map((s) => (
        <div key={s.title} role="group" aria-label={s.title} className="mdl-suggest-section">
          <div className="mdl-suggest-title">{s.title}</div>
          {s.items.map((item) => {
            index += 1
            const i = index
            return (
              <div
                key={`${item.kind}:${item.text}`}
                id={`mdl-suggest-${i}`}
                role="option"
                aria-selected={i === active}
                className="mdl-suggest-item"
                onMouseDown={(e) => {
                  e.preventDefault()
                  onPick(item)
                }}
                onMouseEnter={() => onActive(i)}
              >
                {item.kind === 'model' ? (
                  <OwnerMark owner={ownerOf(item.text)} variant="inline" />
                ) : null}
                {item.word ? (
                  <Lamp
                    signal={item.word.signal}
                    hollow={item.word.signal === 'idle'}
                    label={item.word.label}
                  />
                ) : null}
                <span className={item.kind === 'offer' || item.kind === 'recent' ? 'mdl-suggest-text' : 'mdl-suggest-text mdl-suggest-id'}>
                  <Hits text={item.text} hits={item.hits} />
                </span>
                <span className="mdl-suggest-note">{item.note}</span>
              </div>
            )
          })}
        </div>
      ))}
      <div className="mdl-suggest-foot mdl-keys" aria-hidden="true">
        ↑↓ move · Tab complete filter · Enter open · Esc close · Paste a huggingface.co
        link to open any model
      </div>
    </div>
  )
}
