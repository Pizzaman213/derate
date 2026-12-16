// What a model is for, as the Models tab says it. The server decides a model's
// kind (`models/resolver/kind.py`); this is only the words, and the one hub tag
// the hub search is asked for.

import type { ModelKind } from '../../api/types'

export const KINDS: { id: ModelKind; label: string; task: string }[] = [
  { id: 'text', label: 'Text', task: 'text-generation' },
  { id: 'vision', label: 'Vision', task: 'image-text-to-text' },
  { id: 'speech', label: 'Text to speech', task: 'text-to-speech' },
  { id: 'transcription', label: 'Speech to text', task: 'automatic-speech-recognition' },
  { id: 'embedding', label: 'Embedding', task: 'feature-extraction' },
]

export function kindLabel(kind: ModelKind | null): string {
  return KINDS.find((k) => k.id === kind)?.label ?? 'Kind unknown'
}
