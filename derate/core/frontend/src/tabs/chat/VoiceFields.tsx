import { SPEECH_FORMATS, type SpeechFormat } from '../../api/types'
import { Select, type SelectOption } from '../../components/Select'

interface Props {
  disabled: boolean
  format: SpeechFormat
  onFormat: (f: SpeechFormat) => void
  /** Namespaces the format dropdown against the rest of the composer. */
  idPrefix: string
}

/** The container a speech model answers in.
 *
 *  Drawn in the Chat composer whenever the picked model answers in audio. It
 *  used to carry a voice picker too, fed by `GET /v1/audio/voices`; that list
 *  only ever came from derate's own local `tts` runtime, which is removed
 *  (issue #61 tracks bringing it back), so a speech request names no voice and
 *  the model speaks in its own. */
export function VoiceFields({ disabled, format, onFormat, idPrefix }: Props) {
  const formatOptions: SelectOption<SpeechFormat>[] = SPEECH_FORMATS.map((f) => ({
    value: f,
    label: f,
  }))
  return (
    <div className="speechrow">
      <div className="fld">
        <label htmlFor={`${idPrefix}-format`}>Format</label>
        <Select
          id={`${idPrefix}-format`}
          value={format}
          disabled={disabled}
          options={formatOptions}
          onChange={onFormat}
        />
      </div>

      <span style={{ flex: 1 }} />
    </div>
  )
}
