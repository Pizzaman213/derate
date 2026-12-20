import ds4Logo from '../../../../../.omp/design/logos/ds4.svg'
import llamacppLogo from '../../../../../.omp/design/logos/llamacpp.png'
import ollamaLogo from '../../../../../.omp/design/logos/ollama.svg'
import sglangLogo from '../../../../../.omp/design/logos/sglang.png'
import vllmLogo from '../../../../../.omp/design/logos/vllm.svg'

/** Each engine's mark and its name as its project writes it. The logos are
 *  the projects' own, from `.omp/design/logos/`; the TTS server is derate's
 *  own and has none, so it keeps its initials. One table, so Models ->
 *  Advanced and Settings -> Engines cannot draw an engine two ways. */
export const ENGINE_MARK: Record<string, { name: string; tile: string; logo?: string }> = {
  vllm: { name: 'vLLM', tile: 'vL', logo: vllmLogo },
  sglang: { name: 'SGLang', tile: 'SG', logo: sglangLogo },
  tts: { name: 'TTS', tile: 'TT' },
  llamacpp: { name: 'llama.cpp', tile: 'LC', logo: llamacppLogo },
  ds4: { name: 'ds4', tile: 'DS', logo: ds4Logo },
  ollama: { name: 'Ollama', tile: 'OL', logo: ollamaLogo },
}

/** The tile: the logo when there is one, else the initials. Decorative --
 *  the engine's name is always written beside it. */
export function EngineMark({ engine, small = false }: { engine: string; small?: boolean }) {
  const mark = ENGINE_MARK[engine]
  return (
    <span className={small ? 'mdl-tile mdl-tile-sm' : 'mdl-tile'} aria-hidden="true">
      {mark?.logo ? <img src={mark.logo} alt="" /> : (mark?.tile ?? engine.slice(0, 2).toUpperCase())}
    </span>
  )
}
