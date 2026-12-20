import { Icon } from '../../components/Icon'
import { Select } from '../../components/Select'
import type { SelectOption } from '../../components/Select'
import { HUB_SORTS, SORTS } from './sorts'
import type { HubSort, Sort } from './sorts'
import type { FilterMenuSection } from './query'
import { SearchBox, type SearchBoxProps } from './SearchBox'
import { FilterMenu } from './FilterMenu'
import { LIST_VIEWS } from './views'
import type { ListCounts, ListView } from './views'

export interface ModelToolbarProps extends SearchBoxProps {
  onView(v: ListView): void
  counts: ListCounts
  sort: Sort
  onSort(s: Sort): void
  /** The Hugging Face view's own order, which the hub does. */
  hubSort: HubSort
  onHubSort(s: HubSort): void
  filterTokens: string[]
  /** The Filters menu, worked out only while it is open. */
  menu(): FilterMenuSection[]
  shownCount: number
  showDownloads: boolean
  onShowDownloads(v: boolean): void
  downloadsBadge: number
  linkNote: string
  onDismissLinkNote(): void
  /** Opens the add-a-provider dialog. */
  onAddProvider(): void
}

/** One bar: view, filters and words in one box, the Filters menu, sort, and the
 *  two doors out of the list. */
export function ModelToolbar({
  query,
  onQuery,
  context,
  onSearched,
  view,
  onView,
  counts,
  sort,
  onSort,
  hubSort,
  onHubSort,
  filterTokens,
  menu,
  shownCount,
  showDownloads,
  onShowDownloads,
  downloadsBadge,
  onOpen,
  linkNote,
  onDismissLinkNote,
  onAddProvider,
}: ModelToolbarProps) {
  const viewOptions = LIST_VIEWS.map(
    (v): SelectOption<ListView> => ({ value: v.id, label: `${v.label} · ${counts[v.id].toLocaleString()}${v.id === 'fits' && counts.unchecked ? `, ${counts.unchecked.toLocaleString()} not checked` : ''}` }),
  )
  const sortOptions = SORTS.map((s): SelectOption<Sort> => ({ value: s.id, label: s.label }))
  const hubSortOptions = HUB_SORTS.map((s): SelectOption<HubSort> => ({ value: s.id, label: s.label }))

  return (
    <div className="mdl-toolbar">
      <div className="mdl-search">
        <Select aria-label="View" value={view} options={viewOptions} onChange={onView} />

        <SearchBox
          query={query}
          onQuery={onQuery}
          context={context}
          onSearched={onSearched}
          view={view}
          onOpen={onOpen}
        />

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
