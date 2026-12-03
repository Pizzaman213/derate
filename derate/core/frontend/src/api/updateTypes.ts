/** `GET /api/update`. `channel` is derived from the node's own image name. */
export interface UpdateStatus {
  channel: 'main' | 'dev' | 'unknown'
  image: string
  tracking: string
  build: string
  installed_digest: string
  /** The `sha256:` this install was pinned to with `install.sh --digest`, or ''.
   *  A pinned node is never auto-updated; `reason` says how to move the pin. */
  pinned: string
  latest_digest: string
  /** null when either digest could not be read. */
  update_available: boolean | null
  can_apply: boolean
  reason: string
  applying: boolean
  message: string
}
