// What a model is for, as the Models tab says it. The server decides a model's
// kind (`models/resolver/kind.py`); this is only the words, and the one hub tag
// the hub search is asked for.

import type { ModelKind } from '../../api/types'

/** `words` is what else people type for it, for the search box's offers. */
export const KINDS: { id: ModelKind; label: string; task: string; words: string[] }[] = [
  { id: 'text', label: 'Text', task: 'text-generation', words: ['chat', 'llm'] },
  { id: 'vision', label: 'Vision', task: 'image-text-to-text', words: ['image', 'images', 'multimodal'] },
  { id: 'speech', label: 'Text to speech', task: 'text-to-speech', words: ['tts', 'voice'] },
  { id: 'transcription', label: 'Speech to text', task: 'automatic-speech-recognition', words: ['stt', 'asr'] },
  { id: 'embedding', label: 'Embedding', task: 'feature-extraction', words: ['rerank', 'reranker'] },
]

export function kindLabel(kind: ModelKind | null): string {
  return KINDS.find((k) => k.id === kind)?.label ?? 'Kind unknown'
}
