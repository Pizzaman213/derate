import type { AppEntry, MediaLimits } from '../../api/appsTypes'
import { Icon } from '../../components/Icon'
import { IssueList } from '../../components/IssueList'
import { mediaHint, mediaProblem, moveItem, type PickedImage } from './media'

/** A picked icon, not sent yet: the file, a preview URL of its own bytes, and
 *  why the server would refuse it, if it would. */
export interface Picked {
  key: string
  file: File
  preview: string
  problem: string | null
}

/** One screenshot row, in the form's order: one the server already has
 *  (`name` set, `file` null) or a picked file still to send. */
export interface MediaItem {
  key: string
  name: string | null
  file: File | null
  /** The server's URL for a kept one; an object URL for a picked one. */
  url: string
  caption: string
  /** The caption the server holds; '' for a new one. */
  saved: string
  problem: string | null
}

export interface MediaState {
  icon: Picked | null
  /** Delete the app's current icon on Save (edit only). */
  dropIcon: boolean
  /** Every screenshot, kept and new, in the order the card will show them. */
  items: MediaItem[]
  /** Kept screenshots the user removed, by file name, to DELETE on Save. */
  removed: string[]
}

/** The Media section's starting state: the app's screenshots as the SERVER
 *  lists them (every file, captioned or not), never the draft's list -- which
 *  can leave out a file the folder still has, and a form that cannot see a
 *  file cannot keep from overwriting it. */
export function mediaFrom(app: AppEntry | null): MediaState {
  return {
    icon: null,
    dropIcon: false,
    removed: [],
    items: (app?.screenshots ?? []).map((s) => ({
      key: `server:${s.file}`,
      name: s.file,
      file: null,
      url: s.url,
      caption: s.caption ?? '',
      saved: s.caption ?? '',
      problem: null,
    })),
  }
}

/** Width and height as the browser decodes them; null for an SVG with none. */
async function measure(file: File): Promise<PickedImage> {
  const url = URL.createObjectURL(file)
  try {
    const img = new Image()
    img.src = url
    await img.decode()
    const ok = img.naturalWidth > 0 && img.naturalHeight > 0
    return { name: file.name, type: file.type, size: file.size, width: ok ? img.naturalWidth : null, height: ok ? img.naturalHeight : null }
  } catch {
    return { name: file.name, type: file.type, size: file.size, width: null, height: null }
  } finally {
    URL.revokeObjectURL(url)
  }
}

const keyOf = (file: File) => `${file.name}:${file.size}:${file.lastModified}:${Math.round(performance.now())}`

/** The Media section of the Add app form: an icon with a preview, and up to
 *  the server's limit of screenshots with a caption each, reordered with up
 *  and down. Nothing is sent here -- the dialog does it after the definition
 *  saves (mediaSync.ts), addressing every screenshot by its file name. A file
 *  the server's published limits (`media_limits`) would refuse says so on the
 *  spot, on its own row, and in the summary under the section. */
export function AppMedia({
  app,
  media,
  onMedia,
  limits,
}: {
  /** The app being edited, for its current icon. */
  app: AppEntry | null
  media: MediaState
  onMedia(next: MediaState): void
  limits: MediaLimits
}) {
  const total = media.items.length
  const problems = [media.icon, ...media.items].flatMap((p) => (p?.problem ? [p.problem] : []))
  const currentIcon = media.icon?.preview ?? (media.dropIcon ? null : (app?.icon_url ?? null))

  const chooseIcon = async (files: FileList | null) => {
    const f = files?.[0]
    if (!f) return
    const problem = mediaProblem('icon', await measure(f), limits)
    if (media.icon) URL.revokeObjectURL(media.icon.preview)
    onMedia({ ...media, icon: { key: keyOf(f), file: f, preview: URL.createObjectURL(f), problem }, dropIcon: false })
  }
  const addShots = async (files: FileList | null) => {
    const room = limits.max_screenshots - total
    const chosen = Array.from(files ?? []).slice(0, Math.max(0, room))
    const added = await Promise.all(
      chosen.map(async (f): Promise<MediaItem> => ({
        key: keyOf(f),
        name: null,
        file: f,
        url: URL.createObjectURL(f),
        caption: '',
        saved: '',
        problem: mediaProblem('screenshot', await measure(f), limits),
      })),
    )
    onMedia({ ...media, items: [...media.items, ...added] })
  }
  const edit = (i: number, patch: Partial<MediaItem>) =>
    onMedia({ ...media, items: media.items.map((s, j) => (j === i ? { ...s, ...patch } : s)) })
  const remove = (i: number) => {
    const item = media.items[i]
    if (!item) return
    if (item.file) URL.revokeObjectURL(item.url)
    onMedia({
      ...media,
      items: media.items.filter((_, j) => j !== i),
      removed: item.name ? [...media.removed, item.name] : media.removed,
    })
  }

  return (
    <div className="appwide">
      <span className="applabel">Media</span>
      <div className="appmedia-icon">
        {currentIcon ? <img src={currentIcon} alt="Icon preview" /> : <span className="unit">No icon: the card draws a monogram.</span>}
        <label className="fld">
          <span className="applabel">{currentIcon ? 'Replace icon' : 'Choose icon'}</span>
          <input
            type="file"
            accept={limits.icon_types.join(',')}
            aria-invalid={media.icon?.problem ? true : undefined}
            aria-describedby={media.icon?.problem ? 'appmedia-icon-problem' : undefined}
            onChange={(e) => {
              void chooseIcon(e.target.files)
              e.target.value = ''
            }}
          />
        </label>
        {currentIcon ? (
          <button
            type="button"
            className="ghost"
            onClick={() => {
              if (media.icon) URL.revokeObjectURL(media.icon.preview)
              onMedia({ ...media, icon: null, dropIcon: !media.icon && !!app?.icon_url })
            }}
          >
            Remove icon
          </button>
        ) : null}
      </div>
      {media.icon?.problem ? <RowProblem id="appmedia-icon-problem" text={media.icon.problem} /> : null}
      <span className="unit">{mediaHint('icon', limits)}</span>

      {media.items.map((s, i) => {
        const what = s.file ? s.file.name : s.name
        const problemId = `appmedia-shot-${i}`
        return (
          <div className="appshotrow" key={s.key}>
            <img src={s.url} alt="" />
            <span className="appshotfield">
              <input
                aria-label={`Caption for screenshot ${i + 1}, ${what}`}
                aria-invalid={s.problem ? true : undefined}
                aria-describedby={s.problem ? problemId : undefined}
                value={s.caption}
                placeholder="Caption"
                onChange={(e) => edit(i, { caption: e.target.value })}
              />
              {s.problem ? <RowProblem id={problemId} text={s.problem} /> : null}
            </span>
            <ShotButtons
              n={i + 1}
              onUp={i > 0 ? () => onMedia({ ...media, items: moveItem(media.items, i, -1) }) : undefined}
              onDown={i < media.items.length - 1 ? () => onMedia({ ...media, items: moveItem(media.items, i, 1) }) : undefined}
              onRemove={() => remove(i)}
            />
          </div>
        )
      })}
      {total < limits.max_screenshots ? (
        <label className="fld">
          <span className="applabel">
            Add screenshots ({total} of {limits.max_screenshots})
          </span>
          <input
            type="file"
            multiple
            accept={limits.screenshot_types.join(',')}
            onChange={(e) => {
              void addShots(e.target.files)
              e.target.value = ''
            }}
          />
        </label>
      ) : (
        <span className="unit">{limits.max_screenshots} screenshots is the most a card shows.</span>
      )}
      <span className="unit">{mediaHint('screenshot', limits)}</span>
      {problems.length ? (
        <IssueList label="Media the server will refuse" issues={problems.map((message, i) => ({ id: String(i), level: 'error', message }))} />
      ) : null}
    </div>
  )
}

/** A refused file's sentence on its own row: the fault mark and the words,
 *  referenced by the row's input through aria-describedby. */
function RowProblem({ id, text }: { id: string; text: string }) {
  return (
    <span id={id} className="approwproblem" role="alert">
      <Icon name="x-circle" size={12} label="Refused" />
      {text}
    </span>
  )
}

function ShotButtons({ n, onUp, onDown, onRemove }: { n: number; onUp?: () => void; onDown?: () => void; onRemove(): void }) {
  return (
    <span className="appbtns">
      <button type="button" className="ghost" aria-label={`Move screenshot ${n} up`} disabled={!onUp} onClick={onUp}>
        <Icon name="chevron-up" size={12} decorative />
      </button>
      <button type="button" className="ghost" aria-label={`Move screenshot ${n} down`} disabled={!onDown} onClick={onDown}>
        <Icon name="chevron-down" size={12} decorative />
      </button>
      <button type="button" className="ghost" aria-label={`Remove screenshot ${n}`} onClick={onRemove}>
        <Icon name="trash" size={12} decorative />
      </button>
    </span>
  )
}
