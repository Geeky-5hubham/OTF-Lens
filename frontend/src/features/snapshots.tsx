import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { CheckCheck } from 'lucide-react'
import { tablesApi } from '@/api'
import type { Manifest, SnapshotDetail } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { CopyButton, KeyValue, Section, StatCard } from '@/components/common/blocks'
import { OperationBadge, RefBadge } from '@/components/common/badges'
import { QueryBoundary } from '@/components/common/feedback'
import { Pager } from '@/components/common/Pager'
import { SimpleTable } from '@/components/common/SimpleTable'
import { basename, formatBytes, formatNumber, formatTs } from '@/lib/utils'
import { useSelectionStore } from '@/stores'

export function ManifestsTable({ tableRef, snapshotId, onOpen }: { tableRef: string; snapshotId: string; onOpen?: (m: Manifest) => void }) {
  const [offset, setOffset] = React.useState(0)
  const [limit, setLimit] = React.useState(25)
  React.useEffect(() => setOffset(0), [snapshotId])
  const q = useQuery({ queryKey: ['table', tableRef, 'manifests', snapshotId, offset, limit], queryFn: () => tablesApi.manifests(tableRef, snapshotId, offset, limit), placeholderData: (p) => p })
  return (
    <QueryBoundary query={q} rows={4}>
      {(p) => (
        <div className="space-y-2">
          <SimpleTable caption={`Manifests of snapshot ${snapshotId}`} rows={p.items} rowKey={(m) => m.index} onRowClick={onOpen} columns={[
            { key: 'i', header: '#', cell: (m) => m.index },
            { key: 'p', header: 'Manifest', cell: (m) => <span className="font-mono" title={m.path}>{basename(m.path)}</span> },
            { key: 'c', header: 'Content', cell: (m) => <Badge variant={m.content === 'data' ? 'default' : 'warning'}>{m.content}</Badge> },
            { key: 's', header: 'Spec', align: 'right', cell: (m) => m.partition_spec_id ?? '—' },
            { key: 'q', header: 'Seq', align: 'right', cell: (m) => m.sequence_number ?? '—' },
            { key: 'af', header: 'Added', align: 'right', cell: (m) => formatNumber(m.added_files_count) },
            { key: 'ef', header: 'Existing', align: 'right', cell: (m) => formatNumber(m.existing_files_count) },
            { key: 'df', header: 'Deleted', align: 'right', cell: (m) => formatNumber(m.deleted_files_count) },
            { key: 'ar', header: 'Added rows', align: 'right', cell: (m) => formatNumber(m.added_rows_count) },
            { key: 'l', header: 'Size', align: 'right', cell: (m) => formatBytes(m.length) },
            { key: 'sn', header: 'Added in', cell: (m) => <span className="font-mono">{m.added_snapshot_id ?? '—'}</span> },
          ]} />
          <Pager offset={offset} limit={limit} total={p.total} onChange={setOffset} onLimitChange={(l) => { setLimit(l); setOffset(0) }} limits={[10, 25, 50, 100]} loading={q.isFetching} />
        </div>
      )}
    </QueryBoundary>
  )
}

const KNOWN_SUMMARY = ['added-data-files', 'added-records', 'added-files-size', 'deleted-data-files', 'deleted-records', 'removed-files-size', 'total-records', 'total-files-size', 'total-data-files', 'total-delete-files']

export function SnapshotFields({ s, tableRef }: { s: SnapshotDetail; tableRef: string }) {
  const setSnapshot = useSelectionStore((x) => x.setSnapshot)
  const selected = useSelectionStore((x) => x.snapshotByTable[tableRef] ?? null)
  const base = `/t/${encodeURIComponent(tableRef)}`
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <OperationBadge op={s.operation} />
        {s.is_current && <Badge variant="success">current</Badge>}
        {s.refs.map((r) => <RefBadge key={r} name={r} />)}
        <Button size="sm" variant={selected === s.version_id ? 'secondary' : 'default'} className="ml-auto" disabled={selected === s.version_id} onClick={() => setSnapshot(tableRef, s.version_id)}>
          <CheckCheck className="h-3.5 w-3.5" /> {selected === s.version_id ? 'Selected for all panels' : 'Select this snapshot'}
        </Button>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatCard label="Added files" value={formatNumber(s.added_files)} />
        <StatCard label="Removed files" value={formatNumber(s.removed_files)} />
        <StatCard label="Added records" value={formatNumber(s.added_records)} />
        <StatCard label="Deleted records" value={formatNumber(s.deleted_records)} />
        <StatCard label="Total records" value={formatNumber(s.total_records)} />
        <StatCard label="Total size" value={formatBytes(s.total_bytes)} />
        <StatCard label="Total data files" value={formatNumber(s.total_data_files)} />
        <StatCard label="Total delete files" value={formatNumber(s.total_delete_files)} tone={(s.total_delete_files ?? 0) > 0 ? 'warning' : 'default'} />
      </div>
      <KeyValue mono items={[
        { label: 'Snapshot id', value: s.version_id, copy: s.version_id },
        { label: 'Parent', value: s.parent_id ? <Link className="text-primary hover:underline" to={`${base}/snapshots/${s.parent_id}`}>{s.parent_id}</Link> : 'none (root)' },
        { label: 'Timestamp', value: formatTs(s.timestamp_ms) },
        { label: 'Sequence number', value: s.sequence_number },
        { label: 'Schema id', value: s.schema_id },
        { label: 'Manifest list', value: s.manifest_list, copy: s.manifest_list ?? undefined },
        { label: 'Manifests', value: `${s.manifest_count} (${s.data_manifests} data, ${s.delete_manifests} delete)` },
        ...(s.first_row_id != null ? [{ label: 'First row id', value: s.first_row_id }] : []),
      ]} />
      <Section title="Summary" description="Raw snapshot summary map">
        <SimpleTable caption="Snapshot summary" dense rows={Object.entries(s.summary)} rowKey={([k]) => k} columns={[
          { key: 'k', header: 'Key', cell: ([k]) => <span className={`font-mono ${KNOWN_SUMMARY.includes(k) ? '' : 'text-muted-foreground'}`}>{k}</span> },
          { key: 'v', header: 'Value', cell: ([, v]) => <span className="font-mono">{v}</span> },
        ]} />
      </Section>
    </div>
  )
}

export function SnapshotDetailPanel({ tableRef, snapshotId, onOpenManifest }: { tableRef: string; snapshotId: string; onOpenManifest?: (m: Manifest) => void }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'snapshot', snapshotId], queryFn: () => tablesApi.snapshot(tableRef, snapshotId) })
  return (
    <QueryBoundary query={q} rows={6}>
      {(s) => (
        <div className="space-y-4">
          <SnapshotFields s={s} tableRef={tableRef} />
          <Section title="Manifests" description="Manifest list entries for this snapshot (select a row to open it in the Metadata Explorer)">
            <ManifestsTable tableRef={tableRef} snapshotId={snapshotId} onOpen={onOpenManifest} />
          </Section>
          <CopyButton text={JSON.stringify(s.raw, null, 2)} label="Copy raw snapshot JSON" showLabel />
        </div>
      )}
    </QueryBoundary>
  )
}
