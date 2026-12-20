import { useState } from 'react'
import { useStorage, useCluster } from '../../state/resources'
import { useBackend } from '../../state/backend'
import { Verbatim } from '../../components/Verbatim'
import { ProportionBar } from '../../components/Bars'
import { Readout } from '../../components/Readout'
import { CacheTable } from '../../components/CacheTable'
import { gbytes, sizeLabel } from '../../format'
import { folderFor } from '../../api/modelcache'
import type { CachedModel, Filesystem, NodeStorage } from '../../api/types'

/** Free space is the number an operator decides against, so it is the one that
 *  gets the readout width; the percentage is context for it. */
function tone(severity: Filesystem['severity']): 'ink' | 'warn' | 'fault' {
  return severity === 'critical' ? 'fault' : severity === 'warn' ? 'warn' : 'ink'
}

/** One filesystem's free space and fill bar: the line a closed node row shows. */
function FsBar({ node, fs }: { node: NodeStorage; fs: Filesystem }) {
  return (
    <div className="disk-fs">
      <div className="disk-fs-head">
        <Readout
          value={fs.free / 1024 ** 3}
          decimals={0}
          unit="GiB free"
          width={6}
          size="readout"
          tone={tone(fs.severity)}
          title={`${gbytes(fs.free)} GiB of ${gbytes(fs.total)} GiB free`}
        />
        <span className="unit" style={{ marginLeft: 'auto' }}>
          {gbytes(fs.used, 0)} / {gbytes(fs.used + fs.free, 0)} GiB · {fs.used_pct}% used
        </span>
      </div>
      <ProportionBar
        value={fs.used_pct / 100}
        height={6}
        tone={tone(fs.severity)}
        label={`${node.node_id}: ${fs.used_pct}% of this filesystem used`}
      />
    </div>
  )
}

/** One node: closed, its name and how much disk is left; open, which of our
 *  paths sit on that disk and the weights it holds, with the delete. */
function NodeDisk({
  node,
  servedFolders,
  onDelete,
  busy,
}: {
  node: NodeStorage
  servedFolders: Set<string>
  onDelete: (nodeId: string, m: CachedModel) => void
  busy: string | null
}) {
  // available:false is not an empty disk. Nothing numeric is drawn for it --
  // a 0 here reads as "full", and the server's sentence is the only honest
  // rendering of "we could not look".
  if (!node.available) {
    return (
      <div className="row disk-node-flat" style={{ alignItems: 'flex-start' }}>
        <span className="mono">{node.node_id}</span>
        <span style={{ color: 'var(--ink-muted)' }}>
          <Verbatim text={node.reason ?? 'Not measured.'} />
        </span>
      </div>
    )
  }

  const cache = node.models
  const cacheLine = !cache
    ? 'no model cache reported'
    : !cache.available
      ? 'model cache not measured'
      : `${cache.repos.length} ${cache.repos.length === 1 ? 'model' : 'models'} · ${sizeLabel(cache.total_bytes)}`

  return (
    <details className="disk-node">
      <summary>
        <div className="disk-node-title">
          <span className="mono">{node.node_id}</span>
          <span className="unit">{cacheLine}</span>
        </div>
        {node.filesystems.length ? (
          node.filesystems.map((fs) => <FsBar key={fs.device} node={node} fs={fs} />)
        ) : (
          <div className="unit">no filesystem could be measured</div>
        )}
        {/* On the closed row: without it, a disk we could not look at reads as
            one that was measured. */}
        {node.unreadable.map((u) => (
          <div className="unit" key={u.path} style={{ color: 'var(--warn)' }}>
            <Verbatim text={u.reason} />
          </div>
        ))}
      </summary>

      <div className="disk-node-body">
        {node.filesystems.map((fs) => (
          <div className="unit" key={fs.device}>
            {/* Naming every one of our paths that landed here is what shows an
                operator that two things they think are separate are not. */}
            {fs.mount_paths.join(' · ')}
            {fs.reserved > 0 ? ` · ${gbytes(fs.reserved, 0)} GiB reserved for root` : ''}
          </div>
        ))}
        <CacheTable
          node={node}
          servedFolders={servedFolders}
          onDelete={onDelete}
          busy={busy}
          bare
        />
      </div>
    </details>
  )
}

/** Disk, per node: how much is left, and the downloaded weights filling it.
 *
 *  A filesystem appears once however many of our paths sit on it: the data
 *  root and the resolver cache are usually one disk, and listing them
 *  separately would report the same bytes twice. The weights are the biggest
 *  files on the machine by orders of magnitude, and this is the only place in
 *  the product that can delete them. The control plane does not download
 *  them: the runtime container does, into the host cache it mounts, which is
 *  the same directory the node agent reads here. */
export function DisksCard() {
  const storage = useStorage()
  const cluster = useCluster()
  const { backend, invalidate } = useBackend()
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [freed, setFreed] = useState<string | null>(null)

  // Nodes that could not be read go last: their rows are an error sentence,
  // not a measurement, and should not split the bars an operator compares.
  // The sort is stable, so the server's order holds within each group.
  const nodes = [...(storage.data?.nodes ?? [])].sort(
    (a, b) => Number(!a.available) - Number(!b.available),
  )

  // Anything a non-terminal deployment is serving. The button is withheld for
  // these, and the server refuses them regardless.
  const servedFolders = new Set(
    (cluster.data?.deployments ?? [])
      .filter((d) => d.state !== 'stopped' && d.state !== 'failed')
      .map((d) => folderFor(d.model_id ?? ''))
      .filter((f) => f !== 'models--'),
  )

  const remove = async (nodeId: string, m: CachedModel) => {
    if (
      !window.confirm(
        `Delete ${m.repo_id} from ${nodeId}?\n\n` +
          `This frees ${sizeLabel(m.bytes)} and cannot be undone. Serving this ` +
          `model again re-downloads it.`,
      )
    )
      return
    setBusy(`${nodeId}/${m.folder}`)
    setError(null)
    setFreed(null)
    try {
      const res = await backend.deleteCachedModel(nodeId, m.folder)
      setFreed(`${sizeLabel(res.bytes_freed)} freed from ${nodeId}`)
      invalidate()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="card2">
      <h3>Disks</h3>

      {storage.loading ? (
        <div className="unit">Measuring…</div>
      ) : nodes.length === 0 ? (
        <div className="unit">No nodes in the cluster.</div>
      ) : (
        nodes.map((n) => (
          <NodeDisk
            key={n.node_id}
            node={n}
            servedFolders={servedFolders}
            onDelete={remove}
            busy={busy}
          />
        ))
      )}

      {freed ? <div className="unit">{freed}</div> : null}
      {error || storage.error ? (
        <div
          className="label"
          style={{ color: 'var(--fault)', marginTop: 'var(--space-8)', whiteSpace: 'pre-wrap' }}
        >
          {error ?? storage.error?.message}
        </div>
      ) : null}
    </div>
  )
}
