import { useQuery } from '@tanstack/react-query'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Select } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { CopyLinkButton, PageHeader } from '@/components/common/blocks'
import { OperationBadge, RefBadge } from '@/components/common/badges'
import { DataTable, type Col } from '@/components/common/DataTable'
import { QueryBoundary } from '@/components/common/feedback'
import { Pager } from '@/components/common/Pager'
import { tablesApi } from '@/api'
import type { Snapshot } from '@/api/types'
import { SnapshotGraphView } from '@/features/SnapshotGraph'
import { SnapshotDetailPanel } from '@/features/snapshots'
import { useTableRef } from '@/hooks/useTable'
import { formatBytes, formatNumber, formatTs, parseIntOr } from '@/lib/utils'
import { useSelectionStore } from '@/stores'

const COLUMNS: Col<Snapshot>[] = [
  { id: 'id', header: 'Snapshot', accessorKey: 'version_id', cell: (c) => <span className="font-mono">{c.getValue<string>()}</span> },
  { id: 'op', header: 'Operation', cell: (c) => <OperationBadge op={c.row.original.operation} /> },
  { id: 'ts', header: 'Committed', cell: (c) => formatTs(c.row.original.timestamp_ms) },
  { id: 'parent', header: 'Parent', cell: (c) => <span className="font-mono">{c.row.original.parent_id ?? '—'}</span> },
  { id: 'refs', header: 'Refs', cell: (c) => <span className="flex gap-1">{c.row.original.refs.map((r) => <RefBadge key={r} name={r} />)}</span> },
  { id: 'seq', header: 'Seq', className: 'text-right', cell: (c) => c.row.original.sequence_number ?? '—' },
  { id: 'af', header: 'Added files', className: 'text-right', cell: (c) => formatNumber(c.row.original.added_files) },
  { id: 'rf', header: 'Removed files', className: 'text-right', cell: (c) => formatNumber(c.row.original.removed_files) },
  { id: 'ar', header: 'Added rows', className: 'text-right', cell: (c) => formatNumber(c.row.original.added_records) },
  { id: 'tr', header: 'Total rows', className: 'text-right', cell: (c) => formatNumber(c.row.original.total_records) },
  { id: 'tb', header: 'Total size', className: 'text-right', cell: (c) => formatBytes(c.row.original.total_bytes) },
  { id: 'df', header: 'Delete files', className: 'text-right', cell: (c) => formatNumber(c.row.original.total_delete_files) },
]

export default function SnapshotsPage() {
  const ref = useTableRef()
  const { snapshotId } = useParams()
  const navigate = useNavigate()
  const [sp, setSp] = useSearchParams()
  const setSelected = useSelectionStore((s) => s.setSnapshot)
  const selected = useSelectionStore((s) => s.snapshotByTable[ref] ?? null)
  const offset = parseIntOr(sp.get('offset'), 0)
  const limit = parseIntOr(sp.get('limit'), 25)
  const operation = sp.get('op') ?? ''
  const view = sp.get('view') ?? 'graph'
  const base = `/t/${encodeURIComponent(ref)}/snapshots`
  const setParam = (k: string, v: string | null) => { const n = new URLSearchParams(sp); if (v === null || v === '') n.delete(k); else n.set(k, v); setSp(n, { replace: true }) }

  const list = useQuery({ queryKey: ['table', ref, 'snapshots', 'page', offset, limit, operation], queryFn: () => tablesApi.snapshots(ref, offset, limit, operation || undefined), placeholderData: (p) => p })
  const graph = useQuery({ queryKey: ['table', ref, 'snapshots', 'graph'], queryFn: () => tablesApi.snapshotGraph(ref) })
  const open = (id: string) => { setSelected(ref, id); navigate(`${base}/${id}${sp.toString() ? `?${sp.toString()}` : ''}`) }

  return (
    <div className="space-y-4 p-4">
      <PageHeader title="Snapshots" description="Commit history of the table. Selecting a snapshot makes it the active snapshot for manifests, files, storage, diff, analytics and SQL." actions={<CopyLinkButton />} />
      <Tabs value={view} onValueChange={(v) => setParam('view', v)}>
        <TabsList><TabsTrigger value="graph">Commit graph</TabsTrigger><TabsTrigger value="table">Table</TabsTrigger></TabsList>
        <TabsContent value="graph"><QueryBoundary query={graph} rows={5}>{(g) => <SnapshotGraphView graph={g} selected={snapshotId ?? selected} onSelect={open} />}</QueryBoundary></TabsContent>
        <TabsContent value="table" className="space-y-2">
          <div className="flex items-center gap-2">
            <Select aria-label="Filter by operation" className="h-8 w-44 text-xs" value={operation} onChange={(e) => { const n = new URLSearchParams(sp); n.delete('offset'); if (e.target.value) n.set('op', e.target.value); else n.delete('op'); setSp(n, { replace: true }) }}>
              <option value="">All operations</option><option value="append">append</option><option value="overwrite">overwrite</option><option value="delete">delete</option><option value="replace">replace</option>
            </Select>
          </div>
          <DataTable<Snapshot> caption="Snapshots" columns={COLUMNS} data={list.data?.items ?? []} loading={list.isPending} height={420} rowHeight={36} getRowId={(r) => r.version_id}
            selectedId={snapshotId ?? selected} onRowClick={(r) => open(r.version_id)} empty="No snapshots match." />
          {list.isError && <p role="alert" className="text-sm text-destructive">{list.error instanceof Error ? list.error.message : 'Failed to load snapshots'}</p>}
          {list.data && <Pager offset={offset} limit={limit} total={list.data.total} onChange={(o) => setParam('offset', o ? String(o) : null)} onLimitChange={(l) => { const n = new URLSearchParams(sp); n.set('limit', String(l)); n.delete('offset'); setSp(n, { replace: true }) }} limits={[10, 25, 50, 100]} loading={list.isFetching} />}
        </TabsContent>
      </Tabs>
      <Dialog open={!!snapshotId} onOpenChange={(o) => { if (!o) navigate(`${base}${sp.toString() ? `?${sp.toString()}` : ''}`) }}>
        <DialogContent side="right" className="w-[min(98vw,960px)]">
          <DialogHeader><DialogTitle>Snapshot {snapshotId}</DialogTitle><DialogDescription>Full details, summary counters and manifests. Permalink: {typeof window !== 'undefined' ? `${base}/${snapshotId}` : ''}</DialogDescription></DialogHeader>
          <DialogBody>{snapshotId && <SnapshotDetailPanel tableRef={ref} snapshotId={snapshotId} onOpenManifest={(m) => navigate(`/t/${encodeURIComponent(ref)}/metadata?node=${encodeURIComponent(`manifest:${snapshotId}:${m.index}`)}`)} />}</DialogBody>
        </DialogContent>
      </Dialog>
    </div>
  )
}
