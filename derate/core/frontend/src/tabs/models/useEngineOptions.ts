import { useEffect, useRef, useState } from 'react'
import type { EngineOptions } from '../../api/types'
import { useRuntimes } from '../../state/resources'
import { engineOptionsOf, parserOptions, usingCustomCommand, withOption, type AutoParsers, type FlagRow, type SessionKnobs } from './launchRequest'

export interface EngineOptionControls {
  /** Typed engine knobs WITHOUT env; envRows owns that. */
  engineOptions: EngineOptions
  setEngineOptions: (next: EngineOptions) => void
  autoParsers: AutoParsers
  setAutoParsers: (next: AutoParsers) => void
  /** What the launch will name, whoever picked it. */
  parsers: { reasoning: string | null; tools: string | null }
  envRows: FlagRow[]
  setEnvRows: (next: FlagRow[]) => void
  trustRemoteCode: boolean
  setTrustRemoteCode: (next: boolean) => void
}

/** Runtime-specific launch options, including the remote-code choice beside
 *  the typed options. Family policy stays in the pure request helper. */
export function useEngineOptions(
  input: Pick<SessionKnobs, 'modelId' | 'flags' | 'customCommand' | 'customCommandText'>,
  runtime: string,
) {
  const [engineOptions, setEngineOptions] = useState<EngineOptions>({})
  const [autoParsers, setAutoParsers] = useState<AutoParsers>({ reasoning: true, tools: true })
  const [envRows, setEnvRows] = useState<FlagRow[]>([])
  const runtimes = useRuntimes().data
  const info = runtimes?.find((r) => r.name === runtime)
  const effectiveEngineOptions = parserOptions({ ...input, engineOptions }, autoParsers, {
    reasoning: info?.reasoning_parsers ?? [],
    tools: info?.tool_call_parsers ?? [],
  })
  // The repo's own Python: on by default, and off only when unticked.
  const [trustRemoteCode, setTrustRemoteCode] = useState(true)
  // A profile restores its runtime and this choice together; a runtime change must
  // not reset the value that same restore just supplied.
  const keepTrust = useRef(false)
  useEffect(() => {
    if (keepTrust.current) {
      keepTrust.current = false
      return
    }
    setTrustRemoteCode(true)
    // One engine's functions mean nothing to the next, which refuses them.
    setEngineOptions((o) => (o.functions ? withOption(o, { functions: {} }) : o))
  }, [runtime])

  const controls: EngineOptionControls = {
    engineOptions,
    setEngineOptions,
    autoParsers,
    setAutoParsers,
    parsers: {
      reasoning: effectiveEngineOptions.reasoning_parser ?? null,
      tools: effectiveEngineOptions.tool_call_parser ?? null,
    },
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
      setAutoParsers({ reasoning: false, tools: false })
      setEnvRows(knobs.envRows)
    },
    reset: () => {
      setEngineOptions({})
      setAutoParsers({ reasoning: true, tools: true })
      setEnvRows([])
    },
  }
}
