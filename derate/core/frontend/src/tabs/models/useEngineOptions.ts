import { useEffect, useRef, useState } from 'react'
import type { EngineOptions } from '../../api/types'
import { useRuntimes } from '../../state/resources'
import { engineOptionsOf, reasoningOptions, usingCustomCommand, withOption, type FlagRow, type SessionKnobs } from './launchRequest'

export interface EngineOptionControls {
  /** Typed engine knobs WITHOUT env; envRows owns that. */
  engineOptions: EngineOptions
  setEngineOptions: (next: EngineOptions) => void
  autoReasoning: boolean
  setAutoReasoning: (next: boolean) => void
  automaticReasoningParser: string | null
  envRows: FlagRow[]
  setEnvRows: (next: FlagRow[]) => void
  trustRemoteCode: boolean
  setTrustRemoteCode: (next: boolean) => void
}

/** Runtime-specific launch options, including the remote-code opt-in beside
 *  the typed options. Family policy stays in the pure request helper. */
export function useEngineOptions(
  input: Pick<SessionKnobs, 'modelId' | 'flags' | 'customCommand' | 'customCommandText'>,
  runtime: string,
) {
  const [engineOptions, setEngineOptions] = useState<EngineOptions>({})
  const [autoReasoning, setAutoReasoning] = useState(true)
  const [envRows, setEnvRows] = useState<FlagRow[]>([])
  const runtimes = useRuntimes().data
  const effectiveEngineOptions = reasoningOptions(
    { ...input, engineOptions },
    autoReasoning,
    runtimes?.find((r) => r.name === runtime)?.reasoning_parsers ?? [],
  )
  // Opt-in to the repo's own Python. tts needs it because every architecture
  // that server supports is remote code transformers does not ship.
  const [trustRemoteCode, setTrustRemoteCode] = useState(() => runtime === 'tts')
  // A profile restores its runtime and opt-in together; a runtime change must
  // not reset the value that same restore just supplied.
  const keepTrust = useRef(false)
  useEffect(() => {
    if (keepTrust.current) {
      keepTrust.current = false
      return
    }
    setTrustRemoteCode(runtime === 'tts')
    // One engine's functions mean nothing to the next, which refuses them.
    setEngineOptions((o) => (o.functions ? withOption(o, { functions: {} }) : o))
  }, [runtime])

  const controls: EngineOptionControls = {
    engineOptions,
    setEngineOptions,
    autoReasoning,
    setAutoReasoning,
    automaticReasoningParser: effectiveEngineOptions.reasoning_parser ?? null,
    envRows,
    setEnvRows,
    trustRemoteCode,
    setTrustRemoteCode,
  }
  // Fresh-but-equal options must not refire the session's plan effect.
  const engineJson = usingCustomCommand(input)
    ? ''
    : JSON.stringify(engineOptionsOf({ engineOptions: effectiveEngineOptions, envRows }) ?? null)

  return {
    controls,
    effectiveEngineOptions,
    engineJson,
    restore: (knobs: Pick<SessionKnobs, 'engineOptions' | 'envRows' | 'trustRemoteCode'>, runtimeChanging: boolean) => {
      keepTrust.current = runtimeChanging
      setTrustRemoteCode(knobs.trustRemoteCode)
      setEngineOptions(knobs.engineOptions)
      setAutoReasoning(false)
      setEnvRows(knobs.envRows)
    },
    reset: () => {
      setEngineOptions({})
      setAutoReasoning(true)
      setEnvRows([])
    },
  }
}
