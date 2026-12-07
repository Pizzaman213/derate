// Isolated HTTP-transition fixture: mounts the real hook and real client/providers.
import { createRoot } from 'react-dom/client'
import { BackendProvider, useBackend } from '../../state/backend'
import { RouterProvider } from '../../state/router'
import { useModelSession } from './useModelSession'

function PlanningFixture() {
  const { invalidate } = useBackend()
  const session = useModelSession({ modelId: 'fixture/model', context: null, concurrency: null, preferRoute: false })
  return <>
    <button onClick={invalidate}>Refresh cluster</button>
    <button onClick={() => session.setNodeIds(['cpu'])}>Select CPU</button>
    <button onClick={() => session.setNodeIds(null)}>Select all</button>
    <button onClick={() => session.setRuntime('llamacpp')}>Select llamacpp</button>
    <button onClick={() => session.setTarget('latency')}>Replan</button>
    <button disabled={!session.canServe}>Serve</button>
    <output>{JSON.stringify({ error: session.error, checking: session.checking, approved: session.result !== null, nodes: session.cluster?.nodes.length ?? null })}</output>
  </>
}
createRoot(document.getElementById('root')!).render(
  <BackendProvider><RouterProvider><PlanningFixture /></RouterProvider></BackendProvider>,
)
