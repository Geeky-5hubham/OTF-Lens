import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'
import { filesApi, storageApi, type StorageMode } from '@/api'
import type { FileGroup, FileRef, StorageNode, StorageSummary, TreemapNode } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Input, Select } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { CopyLinkButton, PageHeader, Section } from '@/components/common/blocks'
import { RoleBadge } from '@/components/common/badges'
import { DataTable, type Col } from '@/components/common/DataTable'
import { EmptyState, ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { JobProgress } from '@/components/common/JobProgress'
import { Pager } from '@/components/common/Pager'
import { ChartCard } from '@/components/charts/Chart'
import { StorageGate, useStorageScan } from '@/features/storage/StorageGate'
import { StoragePathDetail } from '@/features/storage/StoragePathDetail'
import { StorageTree } from '@/features/storage/StorageTree'
import { useTableOverview, useTableRef } from '@/hooks/useTable'
import { basename, formatBytes, formatNumber, partitionLabel } from '@/lib/utils'
import { useSelectionStore, usePermission } from '@/stores'

export const ROLES = ['live', 'historical', 'orphan', 'missing', 'outside_location', 'delete_file', 'metadata_file', 'statistics_file'] as const
const ROLE_HELP: Record<string, string> = {
  live: 'Referenced by the current snapshot', historical: 'Referenced only by older snapshots', orphan: 'In storage but referenced by no snapshot', missing: 'Referenced by metadata but absent in storage',
  outside_location: 'Referenced from outside the table location', delete_file: 'Position / equality delete files and deletion vectors', metadata_file: 'metadata.json, manifests and manifest lists', statistics_file: 'Puffin statistics files',
}

export function toEchartsTree(n: TreemapNode, maxDepth = 6, depth = 0): Record<string, unknown> {
  const flagged = (n.orphan ?? 0) > 0 || (n.missing ?? 0) > 0
  return {
    name: n.name, value: Math.max(1, n.bytes), files: n.files, path: n.path,
    ...(flagged ? { itemStyle: { color: '#f59e0b' } } : {}),
    ...(depth < maxDepth && n.children.length ? { children: n.children.map((c) => toEchartsTree(c, maxDepth, depth + 1)) } : {}),
  }
}

function SummaryCards({ summary, role, onRole }: { summary: StorageSummary; role: string; onRole: (r: string) => void }) {
  return (
    <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-8" role="group" aria-label="Classification summary">
      {ROLES.map((r) => {
        const s = summary.by_role[r]
        const active = role === r
        return (
          <button key={r} type="button" aria-pressed={active} onClick={() => onRole(active ? '' : r)} title={ROLE_HELP[r]}
            className={`rounded-lg border bg-card p-2.5 text-left transition-colors hover:bg-accent ${active ? 'ring-2 ring-primary' : ''} ${!s ? 'opacity-60' : ''}`}>
            <RoleBadge role={r} />
            <div className="mt-1 text-lg font-semibold tabular-nums">{formatNumber(s?.files ?? 0)}</div>
            <div className="text-[11px] text-muted-foreground">{formatBytes(s?.bytes ?? 0)}</div>
          </button>
        )
      })}
    </div>
  )
}

function TreemapViews({ tableRef, mode, role, kind }: { tableRef: string; mode: StorageMode; role: string; kind: 'treemap' | 'sunburst' }) {
  const [depth, setDepth] = React.useState(3)
  const q = useQuery({ queryKey: ['table', tableRef, 'storage', 'treemap', mode, role, depth], queryFn: () => storageApi.treemap(tableRef, { depth, mode, role: role || undefined }) })
  if (q.isPending) return <LoadingBlock rows={5} />
  if (q.isError) return <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />
  if (!q.data.ready) return <EmptyState title="Storage not ready" />
  const root = q.data.root
  const tree = toEchartsTree(root, depth)
  const top = [...root.children].sort((a, b) => b.bytes - a.bytes)
  const fmt = (p: { name: string; data: { files?: number }; value: number }) => `${p.name}<br/>${formatBytes(p.value)} · ${formatNumber(p.data.files ?? 0)} files`
  const option = kind === 'treemap'
    ? { tooltip: { formatter: fmt }, series: [{ type: 'treemap', data: (tree.children as unknown[]) ?? [tree], leafDepth: depth, roam: false, breadcrumb: { show: true }, label: { show: true, formatter: '{b}' }, upperLabel: { show: true, height: 20 }, itemStyle: { borderColor: '#fff', borderWidth: 1, gapWidth: 1 } }] }
    : { tooltip: { formatter: fmt }, series: [{ type: 'sunburst', data: (tree.children as unknown[]) ?? [tree], radius: ['8%', '92%'], sort: undefined, label: { rotate: 'radial', minAngle: 8 } }] }
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2"><label htmlFor="tm-depth" className="text-xs text-muted-foreground">Depth</label><Select id="tm-depth" className="h-8 w-20 text-xs" value={depth} onChange={(e) => setDepth(Number(e.target.value))}>{[1, 2, 3, 4, 5, 6].map((d) => <option key={d}>{d}</option>)}</Select><span className="text-xs text-muted-foreground">Top folders by size; amber = contains orphan/missing files.</span></div>
      <ChartCard title={kind === 'treemap' ? 'Storage treemap' : 'Storage sunburst'} height={420} option={option as never}
        summary={`${root.name}: ${formatNumber(root.files)} files, ${formatBytes(root.bytes)}. Largest folder: ${top[0] ? `${top[0].name} (${formatBytes(top[0].bytes)})` : 'none'}.`}
        table={{ headers: ['Folder', 'Files', 'Bytes', 'Orphan', 'Missing'], rows: top.map((c) => [c.name, c.files, c.bytes, c.orphan ?? 0, c.missing ?? 0]) }} />
    </div>
  )
}

function PartitionView({ tableRef, snapshotId }: { tableRef: string; snapshotId?: string }) {
  const [offset, setOffset] = React.useState(0)
  const [limit, setLimit] = React.useState(100)
  const q = useQuery({ queryKey: ['table', tableRef, 'storage', 'partitions', snapshotId, offset, limit], queryFn: () => storageApi.partitions(tableRef, snapshotId, offset, limit), placeholderData: (p) => p })
  const cols: Col<FileGroup>[] = [
    { id: 'p', header: 'Partition', cell: (c) => <span className="font-mono">{c.row.original.grp ?? '(unpartitioned)'}</span> }, { id: 'f', header: 'Files', className: 'text-right', cell: (c) => formatNumber(c.row.original.files) },
    { id: 'r', header: 'Records', className: 'text-right', cell: (c) => formatNumber(c.row.original.records) }, { id: 'b', header: 'Total size', className: 'text-right', cell: (c) => formatBytes(c.row.original.bytes) },
    { id: 'a', header: 'Avg', className: 'text-right', cell: (c) => formatBytes(c.row.original.avg_size) }, { id: 'mn', header: 'Min', className: 'text-right', cell: (c) => formatBytes(c.row.original.min_size) }, { id: 'mx', header: 'Max', className: 'text-right', cell: (c) => formatBytes(c.row.original.max_size) },
  ]
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted-foreground">Files grouped by partition values from manifests (independent of the directory layout).</p>
      {q.isError ? <ErrorPanel error={q.error} /> : <DataTable<FileGroup> caption="Partition groups" columns={cols} data={q.data?.groups ?? []} loading={q.isPending} height={400} />}
      {q.data && <Pager offset={offset} limit={limit} total={q.data.total} onChange={setOffset} onLimitChange={(l) => { setLimit(l); setOffset(0) }} limits={[50, 100, 200, 500]} loading={q.isFetching} />}
    </div>
  )
}

function SnapshotFilesView({ tableRef, snapshotId }: { tableRef: string; snapshotId?: string }) {
  const [offset, setOffset] = React.useState(0)
  const [limit, setLimit] = React.useState(100)
  const q = useQuery({ queryKey: ['table', tableRef, 'storage', 'snapshot-files', snapshotId, offset, limit], queryFn: () => filesApi.list(tableRef, { snapshot_id: snapshotId, offset, limit, sort: 'path' }), placeholderData: (p) => p })
  const cols: Col<FileRef>[] = [
    { id: 't', header: 'Type', cell: (c) => c.row.original.file_type }, { id: 'p', header: 'Path', cell: (c) => <span className="font-mono" title={c.row.original.path}>{basename(c.row.original.path)}</span> },
    { id: 'pt', header: 'Partition', cell: (c) => <span className="font-mono">{partitionLabel(c.row.original.partition)}</span> }, { id: 'r', header: 'Records', className: 'text-right', cell: (c) => formatNumber(c.row.original.record_count) },
    { id: 's', header: 'Size', className: 'text-right', cell: (c) => formatBytes(c.row.original.size_bytes) },
  ]
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted-foreground">Files referenced by snapshot <span className="font-mono">{q.data?.snapshot_id ?? snapshotId ?? 'current'}</span> (change the snapshot in the header).</p>
      {q.isError ? <ErrorPanel error={q.error} /> : <DataTable<FileRef> caption="Snapshot files" columns={cols} data={q.data?.items ?? []} loading={q.isPending} height={400} getRowId={(r, i) => `${r.path}:${i}`} />}
      {q.data && <Pager offset={offset} limit={limit} total={q.data.total} onChange={setOffset} onLimitChange={(l) => { setLimit(l); setOffset(0) }} limits={[50, 100, 200, 500]} loading={q.isFetching} />}
    </div>
  )
}

export default function StoragePage() {
  const ref = useTableRef()
  const [sp, setSp] = useSearchParams()
  const overview = useTableOverview(ref)
  const selected = useSelectionStore((s) => s.snapshotByTable[ref] ?? null)
  const canRun = usePermission('jobs:run')
  const mode = (sp.get('mode') as StorageMode | null) ?? 'compare'
  const role = sp.get('role') ?? ''
  const kind = sp.get('kind') ?? ''
  const view = sp.get('view') ?? 'tree'
  const path = sp.get('path')
  const [q, setQ] = React.useState(sp.get('q') ?? '')
  const [picked, setPicked] = React.useState<StorageNode | null>(null)
  const { scan, jobId } = useStorageScan(ref)
  const setParam = (k: string, v: string) => { const n = new URLSearchParams(sp); if (v) n.set(k, v); else n.delete(k); setSp(n, { replace: true }) }
  const location = overview.data?.table.location

  return (
    <div className="space-y-4 p-4">
      <PageHeader title="Storage Explorer" description="Compare what metadata references with what is actually in object storage: live, historical, orphan and missing files."
        actions={<>
          <CopyLinkButton />
          <Button variant="outline" size="sm" onClick={() => scan.mutate()} loading={scan.isPending} disabled={!canRun}><RefreshCw className="h-3.5 w-3.5" /> Run storage scan</Button>
        </>} />
      {jobId && <JobProgress jobId={jobId} label="Storage scan" />}
      <StorageGate tableRef={ref}>
        {(summary) => (
          <div className="space-y-4">
            <SummaryCards summary={summary} role={role} onRole={(r) => setParam('role', r)} />
            {!summary.listed && <p role="note" className="rounded-md border border-info/40 bg-info/10 px-3 py-2 text-xs">Built from metadata only — storage was not listed, so orphan detection and physical sizes are unavailable. Run a storage scan for the full comparison.</p>}
            <div className="flex flex-wrap items-end gap-3">
              <div><label htmlFor="st-mode" className="mb-1 block text-xs text-muted-foreground">Mode</label><Select id="st-mode" className="h-8 w-44 text-xs" value={mode} onChange={(e) => setParam('mode', e.target.value)}><option value="compare">Compare (metadata + storage)</option><option value="metadata">Metadata only</option><option value="storage">Storage only</option></Select></div>
              <div><label htmlFor="st-role" className="mb-1 block text-xs text-muted-foreground">Role</label><Select id="st-role" className="h-8 w-44 text-xs" value={role} onChange={(e) => setParam('role', e.target.value)}><option value="">All roles</option>{ROLES.map((r) => <option key={r} value={r}>{r.replace('_', ' ')}</option>)}</Select></div>
              <div><label htmlFor="st-kind" className="mb-1 block text-xs text-muted-foreground">Kind</label><Select id="st-kind" className="h-8 w-44 text-xs" value={kind} onChange={(e) => setParam('kind', e.target.value)}><option value="">All kinds</option>{['data', 'position_delete', 'equality_delete', 'deletion_vector', 'manifest', 'manifest_list', 'metadata', 'statistics'].map((k) => <option key={k} value={k}>{k.replace('_', ' ')}</option>)}</Select></div>
              <form className="flex items-end gap-1" onSubmit={(e) => { e.preventDefault(); setParam('q', q.trim()) }}><div><label htmlFor="st-q" className="mb-1 block text-xs text-muted-foreground">Search names</label><Input id="st-q" className="h-8 w-48 text-xs" value={q} onChange={(e) => setQ(e.target.value)} placeholder="file or folder…" /></div><Button size="sm" type="submit" variant="outline">Search</Button></form>
            </div>
            <Tabs value={view} onValueChange={(v) => setParam('view', v)}>
              <TabsList className="flex-wrap"><TabsTrigger value="tree">Tree</TabsTrigger><TabsTrigger value="treemap">Treemap</TabsTrigger><TabsTrigger value="sunburst">Sunburst</TabsTrigger><TabsTrigger value="partitions">Partition-grouped</TabsTrigger><TabsTrigger value="snapshot">Snapshot files</TabsTrigger></TabsList>
              <TabsContent value="tree">
                <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
                  <Section title="Folders & files" description="Lazy-loaded, 200 per page"><div className="h-[480px]"><StorageTree tableRef={ref} mode={mode} role={role} kind={kind} q={sp.get('q') ?? ''} rootPath={location} revealPath={path} selectedPath={picked?.path ?? path} onSelect={setPicked} /></div></Section>
                  <Section title="Details">{picked ? <StoragePathDetail tableRef={ref} node={picked} /> : path ? <p className="text-sm">Revealed <span className="break-all font-mono text-xs">{path}</span>. Select it in the tree for details.</p> : <EmptyState title="Select a folder or file" description="Folder statistics (file count, size, rows, average size, live/orphan/historical) appear here." />}</Section>
                </div>
              </TabsContent>
              <TabsContent value="treemap"><TreemapViews tableRef={ref} mode={mode} role={role} kind="treemap" /></TabsContent>
              <TabsContent value="sunburst"><TreemapViews tableRef={ref} mode={mode} role={role} kind="sunburst" /></TabsContent>
              <TabsContent value="partitions"><PartitionView tableRef={ref} snapshotId={selected ?? undefined} /></TabsContent>
              <TabsContent value="snapshot"><SnapshotFilesView tableRef={ref} snapshotId={selected ?? undefined} /></TabsContent>
            </Tabs>
          </div>
        )}
      </StorageGate>
    </div>
  )
}
