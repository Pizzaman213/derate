import { useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { Icon } from '../../components/Icon'
import { Lamp } from '../../components/Lamp'
import { Select } from '../../components/Select'
import type { SelectOption } from '../../components/Select'
import type { ModelRow } from './rows'
import { HUB_SORTS, SORTS } from './sorts'
import type { HubSort, Sort } from './sorts'
import { joinBar, parseQuery, splitBar, suggest, withoutChip } from './query'
import type { FilterMenuSection, SuggestNode, Suggestion } from './query'
import { FilterMenu } from './FilterMenu'
import { Hits } from './Hits'
import { OwnerMark, useAvatars } from './OwnerMark'
import { ownerOf } from './owner'
import { bandWord } from './verdictView'
import { LIST_VIEWS } from './views'
import type { ListView } from './views'

export interface ModelToolbarProps {
  query: string
  onQuery(q: string): void
  /** Earlier searches, offered while the bar is empty. */
  recent: string[]
  /** A search that was used, not merely typed. */
  onSearched(q: string): void
  view: ListView
  onView(v: ListView): void
  counts: Record<ListView, number>
  sort: Sort
  onSort(s: Sort): void
  /** The Hugging Face view's own order, which the hub does. */
  hubSort: HubSort
  onHubSort(s: HubSort): void
  nodes: SuggestNode[]
  rows: ModelRow[]
  filterTokens: string[]
  /** The Filters menu, worked out only while it is open. */
  menu(): FilterMenuSection[]
  shownCount: number
  showDownloads: boolean
  onShowDownloads(v: boolean): void
  downloadsBadge: number
  onOpen(modelId: string, quant: string | null, fromLink: boolean): void
  linkNote: string
  onDismissLinkNote(): void
  /** The server's pin list, for the `pinned` filter's suggestions. */
  pins?: ReadonlySet<string>
  /** Opens the add-a-provider dialog. */
  onAddProvider(): void
}

/** One bar: view, filters and words in one box, the Filters menu, sort, and the
 *  two doors out of the list.
 *
 *  The suggestion list is data from `query.ts::suggest`; this component only
 *  moves an active index across it and applies what was chosen. Choosing a
 *  filter rewrites the box and keeps focus, because a filter is half a
 *  question; choosing a model opens it, because that is a whole one. */
export function ModelToolbar({
  query,
  onQuery,
  recent,
  onSearched,
  view,
  onView,
  counts,
  sort,
  onSort,
  hubSort,
  onHubSort,
  nodes,
  rows,
  filterTokens,
  menu,
  shownCount,
  showDownloads,
  onShowDownloads,
  downloadsBadge,
  onOpen,
  linkNote,
  onDismissLinkNote,
  pins,
  onAddProvider,
}: ModelToolbarProps) {
  const inputRef = useRef<HTMLInputElement>(null)
  const blurTimer = useRef<number | null>(null)
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)

  useAvatars()
  const sections = useMemo(() => suggest(query, { nodes, rows, pins, recent }), [query, nodes, rows, pins, recent])
  const flat = useMemo(() => sections.flatMap((s) => s.items), [sections])
  const shown = open && sections.length > 0
  const bar = useMemo(() => splitBar(query), [query])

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
    if (item.action.type === 'query') {
      onQuery(item.action.query)
      setActive(-1)
      setOpen(true)
      inputRef.current?.focus()
      return
    }
    onSearched(query)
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

  const viewOptions = LIST_VIEWS.map(
    (v): SelectOption<ListView> => ({ value: v.id, label: `${v.label} · ${counts[v.id]}` }),
  )
  const sortOptions = SORTS.map((s): SelectOption<Sort> => ({ value: s.id, label: s.label }))
  const hubSortOptions = HUB_SORTS.map((s): SelectOption<HubSort> => ({ value: s.id, label: s.label }))

  let index = -1
  return (
    <div className="mdl-toolbar">
      <div className="mdl-search">
        <Select aria-label="View" value={view} options={viewOptions} onChange={onView} />

        <div className="mdl-search-box">
          <span className="mdl-search-icon">
            <Icon name="search" size={14} decorative />
          </span>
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
                : view === 'hub'
                  ? 'Search Hugging Face, or paste a link'
                  : 'Search models, or paste a huggingface.co link'
            }
            onChange={(e) => {
              onQuery(joinBar(bar.tokens, e.target.value))
              setOpen(true)
              setActive(-1)
            }}
            onFocus={() => {
              if (blurTimer.current != null) window.clearTimeout(blurTimer.current)
              setOpen(true)
            }}
            onBlur={() => {
              // Late, so a click on an item lands before the list goes.
              blurTimer.current = window.setTimeout(() => {
                setOpen(false)
                setActive(-1)
              }, 120)
            }}
            onKeyDown={onKeyDown}
          />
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
                          apply(item)
                        }}
                        onMouseEnter={() => setActive(i)}
                      >
                        {item.kind === 'model' ? (
                          <OwnerMark owner={ownerOf(item.text)} variant="inline" />
                        ) : null}
                        {item.band ? (
                          <Lamp
                            signal={bandWord(item.band, false).signal}
                            hollow={bandWord(item.band, false).signal === 'idle'}
                            label={bandWord(item.band, false).label}
                          />
                        ) : null}
                        <span className="mdl-suggest-text">
                          <Hits text={item.text} hits={item.hits} />
                        </span>
                        <span className="mdl-suggest-note">{item.note}</span>
                      </div>
                    )
                  })}
                </div>
              ))}
              <div className="mdl-suggest-foot" aria-hidden="true">
                ↑↓ move · Tab complete filter · Enter open · Esc close · Paste a huggingface.co
                link to open any model
              </div>
            </div>
          ) : null}
        </div>

        <FilterMenu
          query={query}
          onQuery={onQuery}
          active={filterTokens.length}
          menu={menu}
          shownCount={shownCount}
        />

        {view === 'hub' ? (
          <Select aria-label="Sort models" value={hubSort} options={hubSortOptions} onChange={onHubSort} />
        ) : (
          <Select aria-label="Sort models" value={sort} options={sortOptions} onChange={onSort} />
        )}

        <button
          type="button"
          className="mdl-search-btn"
          aria-pressed={showDownloads}
          onClick={() => onShowDownloads(!showDownloads)}
        >
          Downloads
          {downloadsBadge > 0 ? <span className="mdl-badge">{downloadsBadge}</span> : null}
        </button>

        <button
          type="button"
          className="mdl-search-btn"
          onClick={onAddProvider}
        >
          <Icon name="plus" size={14} decorative />
          Provider
        </button>
      </div>

      {linkNote ? (
        <div className="mdl-linknote" role="status">
          <Icon name="link" size={14} decorative />
          <span className="label">{linkNote}</span>
          <button
            type="button"
            className="mdl-filter-remove"
            aria-label="Dismiss"
            onClick={onDismissLinkNote}
          >
            <Icon name="close" size={12} decorative />
          </button>
        </div>
      ) : null}
    </div>
  )
}
