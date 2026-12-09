import type { SettingSource } from '../../api/types'

/** Where a setting's value came from, as each Policy card prints it under
 *  the control. One copy: three cards used to carry their own. */
export const SOURCE_LABEL: Record<SettingSource, string> = {
  env: 'set by env',
  file: 'file',
  default: 'default',
}
