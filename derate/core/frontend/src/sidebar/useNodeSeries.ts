import { useTelemetrySeries } from '../state/telemetry'
import { nodeSeries, useNodeHistory, type HistoryWindow } from '../state/history'
import type { TelemetryPoint } from '../state/useTelemetry'

export interface NodeSeries {
  power: TelemetryPoint[]
  mem: TelemetryPoint[]
  util: TelemetryPoint[]
}

/** One node's three traces for the chosen window: the browser's 60 s ring for
 *  `live`, the coordinator's archive otherwise. Memory is a percentage in both,
 *  so a card can compare them without knowing which it got. */
export function useNodeSeries(nodeId: string, window: HistoryWindow, memTotal: number): NodeSeries {
  const tel = useTelemetrySeries()
  const hist = useNodeHistory(nodeId, window)
  if (window === 'live') {
    return {
      power: tel.nodePower[nodeId] ?? [],
      mem: tel.nodeMem[nodeId] ?? [],
      util: tel.nodeUtil[nodeId] ?? [],
    }
  }
  const h = hist.data ?? null
  return {
    power: nodeSeries(h, 'power'),
    mem: nodeSeries(h, 'mem', memTotal),
    util: nodeSeries(h, 'util'),
  }
}
