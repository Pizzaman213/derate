import type { SelectOption } from '../../components/Select'

/** A filter's choices: "all" first, then what the server lists -- and the value
 *  the URL holds even when the server no longer lists it, so a filter that is
 *  on is never shown as something else. */
export function withAll(options: SelectOption<string>[], held?: string | null): SelectOption<string>[] {
  const missing = held && !options.some((o) => o.value === held) ? [{ value: held, label: held }] : []
  return [{ value: '', label: 'all' }, ...missing, ...options]
}
