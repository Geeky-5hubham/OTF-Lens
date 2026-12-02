import { useQuery } from '@tanstack/react-query'
import { storageApi } from '@/api'
import type { StorageNode } from '@/api/types'
import { KeyValue } from '@/components/common/blocks'
import { RoleBadge } from '@/components/common/badges'
import { QueryBoundary } from '@/components/common/feedback'
import { FileActionButtons, useFileActions } from '@/features/metadata/NodeDetails'
import { formatBytes, formatNumber, formatTs } from '@/lib/utils'

/** Everything known about one storage path: classification, physical object, and manifest references. */
export function StoragePathDetail({ tableRef, node }: { tableRef: string; node: StorageNode }) {
  const actions = useFileActions(tableRef)
  const q = useQuery({ queryKey: ['table', tableRef, 'storage', 'path', node.path], queryFn: () => storageApi.path(tableRef, node.path), enabled: node.type === 'file' })
  if (node.type === 'folder') {
    return (
      <KeyValue mono items={[
        { label: 'Folder', value: node.path, copy: node.path }, { label: 'Files', value: formatNumber(node.file_count) }, { label: 'Total size', value: formatBytes(node.total_bytes) },
        { label: 'Rows', value: formatNumber(node.total_rows) }, { label: 'Average file size', value: formatBytes(node.avg_file_bytes) }, { label: 'Live', value: node.live }, { label: 'Historical', value: node.historical },
        { label: 'Orphan', value: node.orphan }, { label: 'Missing', value: node.missing }, { label: 'Delete files', value: node.delete_files }, { label: 'Outside location', value: node.outside },
      ]} />
    )
  }
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2"><RoleBadge role={node.role} /><span className="text-xs text-muted-foreground">kind: {node.kind}</span></div>
      <KeyValue mono items={[
        { label: 'Path', value: node.path, copy: node.path }, { label: 'Size', value: formatBytes(node.size) }, { label: 'Records', value: formatNumber(node.records) }, { label: 'Partition', value: node.partition ?? '—' },
        { label: 'In metadata', value: String(node.in_metadata) }, { label: 'In storage', value: node.in_storage === null ? 'not listed' : String(node.in_storage) }, { label: 'Snapshots referencing', value: node.snapshot_count ?? '—' },
      ]} />
      <QueryBoundary query={q} rows={2}>
        {(p) => (
          <>
            <KeyValue items={[{ label: 'Manifest entries', value: p.manifest_entries }, { label: 'Type guess', value: p.type_guess }, { label: 'Physical object', value: p.physical.exists === null ? `unknown (${p.physical.error})` : p.physical.exists ? `exists · ${formatBytes(p.physical.size ?? null)} · modified ${formatTs(p.physical.mtime_ms ?? null)}` : 'missing' }]} />
            {p.manifest_entries > 0 && <FileActionButtons path={node.path} fileType={p.type_guess} actions={actions} />}
          </>
        )}
      </QueryBoundary>
      {actions.overlays}
    </div>
  )
}
