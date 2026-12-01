// The media half of a Save, as a plain function: the backend calls are
// injected, so mediaSync.check.mjs drives it with fakes and pins its order.
// React-free for the same reason the rest of this folder's logic is.
//
// Every screenshot is addressed by its FILE NAME, never by position. Position
// addressing deleted the wrong file (saving the definition reorders the
// server's list before a DELETE-by-position ran) and let a new upload take
// slot 1 over an uncaptioned 01.png the form had never been shown.
//
// The order, after the definition is written:
//   1. the icon -- PUT the new one, or DELETE when it was removed;
//   2. DELETE each removed screenshot by name (404 `no_media` = already gone);
//   3. PATCH each kept screenshot whose caption changed;
//   4. POST each new screenshot, in the form's order; the server names it,
//      and the name is read back off the answer's `file`;
//   5. PUT the full order, by name, when the form's differs from the server's.
// Every step is idempotent per file, and whatever succeeded is folded into the
// returned state, so calling this again with it sends only what is left.

import { orderFor } from './media'

/** A screenshot in the form's order: one already on the server (`name`), or
 *  a picked file still to send (`name` null until the POST answers). */
export interface ShotItem<F> {
  key: string
  name: string | null
  file: F | null
  caption: string
  /** The caption the server holds, for a kept one. */
  saved: string
}

export interface SyncState<F> {
  /** A new icon to PUT, or null. */
  icon: F | null
  /** DELETE the current icon (it was removed and nothing replaced it). */
  dropIcon: boolean
  /** Removed screenshots, by name, not deleted yet. */
  removed: string[]
  /** The form's screenshots, in the form's order. */
  items: ShotItem<F>[]
  /** The screenshot names the server lists, in its order, as last known. */
  server: string[]
}

export interface MediaApi<F> {
  putIcon(file: F): Promise<unknown>
  deleteIcon(): Promise<unknown>
  deleteShot(name: string): Promise<unknown>
  caption(name: string, caption: string): Promise<unknown>
  /** POST one file; answers the name the server gave it. */
  addShot(file: F, caption: string): Promise<string>
  putOrder(order: string[]): Promise<unknown>
  /** Whether a refusal means "that file is already gone". */
  isGone(e: unknown): boolean
  describe(e: unknown): string[]
  nameOf(file: F): string
}

export async function runMediaPlan<F>(
  state: SyncState<F>,
  api: MediaApi<F>,
): Promise<{ state: SyncState<F>; failed: string[]; uploaded: F[] }> {
  const failed: string[] = []
  const uploaded: F[] = []
  let { icon, dropIcon } = state
  const removed = [...state.removed]
  let server = [...state.server]
  const items = state.items.map((i) => ({ ...i }))

  if (icon !== null) {
    try {
      await api.putIcon(icon)
      uploaded.push(icon)
      icon = null
      dropIcon = false
    } catch (e) {
      failed.push(...api.describe(e).map((l) => `${api.nameOf(icon!)}: ${l}`))
    }
  } else if (dropIcon) {
    try {
      await api.deleteIcon()
      dropIcon = false
    } catch (e) {
      if (api.isGone(e)) dropIcon = false
      else failed.push(...api.describe(e))
    }
  }

  for (const name of [...removed]) {
    try {
      await api.deleteShot(name)
    } catch (e) {
      if (!api.isGone(e)) {
        failed.push(...api.describe(e).map((l) => `${name}: ${l}`))
        continue
      }
    }
    removed.splice(removed.indexOf(name), 1)
    server = server.filter((f) => f !== name)
  }

  for (const item of items) {
    if (item.name === null || item.caption === item.saved) continue
    try {
      await api.caption(item.name, item.caption)
      item.saved = item.caption
    } catch (e) {
      failed.push(...api.describe(e).map((l) => `${item.name}: ${l}`))
    }
  }

  for (const item of items) {
    if (item.name !== null || item.file === null) continue
    try {
      const name = await api.addShot(item.file, item.caption)
      uploaded.push(item.file)
      item.name = name
      item.saved = item.caption
      item.file = null
      server = [...server, name]
    } catch (e) {
      failed.push(...api.describe(e).map((l) => `${api.nameOf(item.file!)}: ${l}`))
    }
  }

  const order = orderFor(
    items.flatMap((i) => (i.name ? [i.name] : [])),
    server,
  )
  if (order) {
    try {
      await api.putOrder(order)
      server = order
    } catch (e) {
      failed.push(...api.describe(e))
    }
  }

  return { state: { icon, dropIcon, removed, items, server }, failed, uploaded }
}
