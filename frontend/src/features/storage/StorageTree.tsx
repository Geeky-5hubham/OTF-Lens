import * as React from 'react'
import { File, FileCog, FileText, Folder, FolderOpen, Trash2 } from 'lucide-react'
import { storageApi, type StorageMode } from '@/api'
import type { StorageFile, StorageNode } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { RoleBadge } from '@/components/common/badges'
import { VirtualTree } from '@/components/tree/VirtualTree'
import { useLazyTree } from '@/components/tree/useLazyTree'
import { formatBytes, formatNumber } from '@/lib/utils'

const getId = (n: StorageNode) => n.path
const hasChildren = (n: StorageNode) => n.type === 'folder'

function FileIcon({ f }: { f: StorageFile }) {
  if (f.role === 'delete_file') return <Trash2 className="h-4 w-4 text-warning" />
  if (f.kind === 'manifest' || f.kind === 'manifest_list' || f.kind === 'metadata') return <FileCog className="h-4 w-4 text-muted-foreground" />
  if (f.kind === 'data') return <FileText className="h-4 w-4 text-primary" />
  return <File className="h-4 w-4 text-muted-foreground" />
}

/** Lazy, virtualized folder tree backed by GET /storage/children (folders first, 200 per page). */
export function StorageTree({ tableRef, mode, role, kind, q, revealPath, rootPath, selectedPath, onSelect, height = '100%' }: {
  tableRef: string
  mode: StorageMode
  role?: string
  kind?: string
  q?: string
  revealPath?: string | null
  rootPath?: string
  selectedPath?: string | null
  onSelect: (n: StorageNode) => void
  height?: number | string
}) {
  const initialExpanded = React.useMemo(() => {
    if (!revealPath || !rootPath) return []
    const base = rootPath.replace(/\/+$/, '')
    if (!revealPath.startsWith(`${base}/`)) return []
    const parts = revealPath.slice(base.length + 1).split('/')
    parts.pop()
    const out: string[] = []
    let cur = base
    for (const p of parts) { cur = `${cur}/${p}`; out.push(cur) }
    return out
  }, [revealPath, rootPath])
  const tree = useLazyTree<StorageNode>({
    getId, hasChildren, initialExpanded, resetKey: `${tableRef}|${mode}|${role ?? ''}|${kind ?? ''}|${q ?? ''}|${revealPath ?? ''}`,
    fetchChildren: async (parentId, offset) => {
      const r = await storageApi.children(tableRef, { mode, directory: parentId ?? undefined, role: role || undefined, kind: kind || undefined, q: q || undefined, offset, limit: 200 })
      if (!r.ready) throw new Error('Storage comparison is not ready')
      return { nodes: r.nodes, hasMore: r.offset + r.nodes.length < r.total }
    },
  })
  return (
    <VirtualTree<StorageNode>
      rows={tree.rows} ariaLabel="Storage tree" height={height} selectedId={selectedPath}
      onToggle={tree.toggle} onExpand={tree.expand} onCollapse={tree.collapse} onLoadMore={tree.loadMore} onRetry={tree.retry}
      onSelect={(n) => onSelect(n)} rowHeight={30}
      renderNode={(n) => n.type === 'folder' ? (
        <span className="flex min-w-0 items-center gap-1.5">
          {tree.expanded.has(n.path) ? <FolderOpen className="h-4 w-4 text-warning" /> : <Folder className="h-4 w-4 text-warning" />}
          <span className="truncate">{n.name}</span>
          <span className="text-[11px] text-muted-foreground">{formatNumber(n.file_count)} files · {formatBytes(n.total_bytes)}</span>
          {n.orphan > 0 && <Badge variant="warning">{n.orphan} orphan</Badge>}
          {n.missing > 0 && <Badge variant="destructive">{n.missing} missing</Badge>}
        </span>
      ) : (
        <span className="flex min-w-0 items-center gap-1.5">
          <FileIcon f={n} />
          <span className="truncate">{n.name}</span>
          <RoleBadge role={n.role} />
          <span className="text-[11px] text-muted-foreground">{formatBytes(n.size)}{n.records != null ? ` · ${formatNumber(n.records)} rows` : ''}</span>
        </span>
      )}
    />
  )
}
