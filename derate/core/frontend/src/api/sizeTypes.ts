/** One size the plan could be served at (`backend/models/fit/sizing.py`). Two
 *  choices that come out the same are one entry with both names. */
export interface SizeChoice {
  /** 'more' | 'balanced' | 'longest', the server's vocabulary. */
  names: string[]
  context: number
  concurrency: number
  total_bytes: number
}
