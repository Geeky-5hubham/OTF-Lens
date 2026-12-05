import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { FileSearch, FolderSearch, GitCommit, History, Microscope } from 'lucide-react'
import { filesApi, tablesApi } from '@/api'
import type { ColumnStats, Manifest, ManifestEntry, SchemaField } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { KeyValue, Section } from '@/components/common/blocks'
import { EntryStatusBadge, FileTypeBadge, OperationBadge, RefBadge } from '@/components/common/badges'
import { EmptyState, QueryBoundary } from '@/components/common/feedback'
import { Pager } from '@/components/common/Pager'
import { SimpleTable } from '@/components/common/SimpleTable'
import { FileHistoryDrawer } from '@/features/files/HistoryDrawer'
import { FileInspectorDrawer, inspectorFor, type InspectorKind } from '@/features/files/Inspectors'
import { ManifestsTable, SnapshotDetailPanel } from '@/features/snapshots'
import { useTableOverview } from '@/hooks/useTable'
import { basename, formatBytes, formatNumber, formatTs, formatValue, partitionLabel } from '@/lib/utils'
import { useSelectionStore } from '@/stores'
import { nodeTitle, parseNodeId, type NodeRef } from './nodes'

export function flattenFields(fields: SchemaField[], prefix = ''): { path: string; f: SchemaField }[] {
  return fields.flatMap((f) => [{ path: `${prefix}${f.name}`, f }, ...flattenFields(f.children, `${prefix}${f.name}.`)])
}

export function SchemaFieldsTable({ fields }: { fields: SchemaField[] }) {
  return (
    <SimpleTable caption="Schema fields" dense rows={flattenFields(fields)} rowKey={(r) => `${r.f.id}-${r.path}`} columns={[
      { key: 'id', header: 'Field id', align: 'right', cell: (r) => r.f.id },
      { key: 'n', header: 'Name', cell: (r) => <span className="font-mono" style={{ paddingLeft: (r.path.split('.').length - 1) * 12 }}>{r.f.name}</span> },
      { key: 't', header: 'Type', cell: (r) => <span className="font-mono">{r.f.type}</span> },
      { key: 'r', header: 'Required', cell: (r) => (r.f.required ? <Badge variant="warning">required</Badge> : 'optional') },
      { key: 'd', header: 'Doc', cell: (r) => r.f.doc ?? '—' },
      { key: 'df', header: 'Defaults', cell: (r) => (r.f.initial_default != null || r.f.write_default != null ? `init=${formatValue(r.f.initial_default)} write=${formatValue(r.f.write_default)}` : '—') },
    ]} />
  )
}

export function useFileActions(tableRef: string) {
  const navigate = useNavigate()
  const [inspect, setInspect] = React.useState<{ path: string; file_type: string; kind?: InspectorKind } | null>(null)
  const [history, setHistory] = React.useState<string | null>(null)
  const overlays = (
    <>
      <FileInspectorDrawer tableRef={tableRef} file={inspect} initial={inspect?.kind} onClose={() => setInspect(null)} />
      <FileHistoryDrawer tableRef={tableRef} path={history} onClose={() => setHistory(null)} />
    </>
  )
  return { overlays, setInspect, setHistory, showInStorage: (path: string) => navigate(`/t/${encodeURIComponent(tableRef)}/storage?path=${encodeURIComponent(path)}`) }
}

export function FileActionButtons({ path, fileType, actions }: { path: string; fileType: string; actions: ReturnType<typeof useFileActions> }) {
  const kind = inspectorFor({ path, file_type: fileType })
  return (
    <div className="flex flex-wrap gap-1.5">
      <Button size="sm" variant="outline" onClick={() => actions.showInStorage(path)}><FolderSearch className="h-3.5 w-3.5" /> Show in storage tree</Button>
      <Button size="sm" variant="outline" onClick={() => actions.setHistory(path)}><History className="h-3.5 w-3.5" /> File history</Button>
      {kind && <Button size="sm" variant="outline" onClick={() => actions.setInspect({ path, file_type: fileType })}><Microscope className="h-3.5 w-3.5" /> Open {kind === 'parquet' ? 'Parquet' : kind === 'puffin' ? 'Puffin' : 'delete-file'} inspector</Button>}
    </div>
  )
}

function ColumnMetrics({ columns }: { columns: ColumnStats[] }) {
  return (
    <SimpleTable caption="Column metrics" dense rows={columns} rowKey={(c) => c.field_id} columns={[
      { key: 'i', header: 'Field id', align: 'right', cell: (c) => c.field_id }, { key: 'c', header: 'Column', cell: (c) => <span className="font-mono">{c.column ?? '—'}</span> },
      { key: 'v', header: 'Values', align: 'right', cell: (c) => formatNumber(c.value_count) }, { key: 'n', header: 'Nulls', align: 'right', cell: (c) => formatNumber(c.null_count) },
      { key: 'nan', header: 'NaN', align: 'right', cell: (c) => formatNumber(c.nan_count) }, { key: 's', header: 'Size', align: 'right', cell: (c) => formatBytes(c.size_bytes) },
      { key: 'lo', header: 'Lower bound', cell: (c) => <span className="font-mono">{formatValue(c.lower_bound)}</span> }, { key: 'up', header: 'Upper bound', cell: (c) => <span className="font-mono">{formatValue(c.upper_bound)}</span> },
    ]} />
  )
}

function EntriesView({ tableRef, snapshotId, index }: { tableRef: string; snapshotId: string; index: number }) {
  const [offset, setOffset] = React.useState(0)
  const [limit, setLimit] = React.useState(25)
  const [picked, setPicked] = React.useState<ManifestEntry | null>(null)
  const actions = useFileActions(tableRef)
  React.useEffect(() => { setOffset(0); setPicked(null) }, [snapshotId, index])
  const q = useQuery({ queryKey: ['table', tableRef, 'entries', snapshotId, index, offset, limit], queryFn: () => tablesApi.manifestEntries(tableRef, snapshotId, index, offset, limit), placeholderData: (p) => p })
  return (
    <QueryBoundary query={q} rows={5}>
      {(p) => {
        const cur = picked ?? p.items[0] ?? null
        return (
          <Tabs defaultValue="entries">
            <TabsList><TabsTrigger value="entries">Entries ({formatNumber(p.total)})</TabsTrigger><TabsTrigger value="metrics">Column metrics</TabsTrigger></TabsList>
            <TabsContent value="entries" className="space-y-2">
              <SimpleTable caption="Manifest entries" rows={p.items} rowKey={(e) => e.path} onRowClick={setPicked} columns={[
                { key: 's', header: 'Status', cell: (e) => <EntryStatusBadge status={e.entry_status ?? e.status} /> },
                { key: 'sn', header: 'Snapshot', cell: (e) => <span className="font-mono">{e.snapshot_id ?? '—'}</span> },
                { key: 'ds', header: 'Data seq', align: 'right', cell: (e) => e.data_sequence_number ?? e.sequence_number ?? '—' },
                { key: 'fs', header: 'File seq', align: 'right', cell: (e) => e.file_sequence_number ?? '—' },
                { key: 't', header: 'Type', cell: (e) => <FileTypeBadge type={e.file_type} /> },
                { key: 'p', header: 'Path', cell: (e) => <span className="font-mono" title={e.path}>{basename(e.path)}</span> },
                { key: 'f', header: 'Format', cell: (e) => e.file_format ?? '—' },
                { key: 'pt', header: 'Partition', cell: (e) => <span className="font-mono">{partitionLabel(e.partition)}</span> },
                { key: 'r', header: 'Records', align: 'right', cell: (e) => formatNumber(e.record_count) },
                { key: 'z', header: 'Size', align: 'right', cell: (e) => formatBytes(e.size_bytes) },
              ]} />
              <Pager offset={offset} limit={limit} total={p.total} onChange={setOffset} onLimitChange={(l) => { setLimit(l); setOffset(0) }} limits={[10, 25, 50, 100]} loading={q.isFetching} />
              {cur && <FileActionButtons path={cur.path} fileType={cur.file_type} actions={actions} />}
            </TabsContent>
            <TabsContent value="metrics" className="space-y-2">
              {cur ? (
                <>
                  <p className="text-xs text-muted-foreground">Metrics of <span className="font-mono">{basename(cur.path)}</span> (click a row in Entries to switch file).</p>
                  {cur.statistics?.columns.length ? <ColumnMetrics columns={cur.statistics.columns} /> : <EmptyState title="No column metrics recorded" description="The writer did not store lower/upper bounds or counts for this file." />}
                </>
              ) : <EmptyState title="No entries" />}
            </TabsContent>
            {actions.overlays}
          </Tabs>
        )
      }}
    </QueryBoundary>
  )
}

function ManifestView({ tableRef, snapshotId, index, onOpenEntries }: { tableRef: string; snapshotId: string; index: number; onOpenEntries: () => void }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'manifest', snapshotId, index], queryFn: () => tablesApi.manifestEntries(tableRef, snapshotId, index, 0, 1) })
  return (
    <QueryBoundary query={q}>
      {(p) => {
        const m = p.manifest as Omit<Manifest, 'index'>
        return (
          <div className="space-y-4">
            <KeyValue mono items={[
              { label: 'Path', value: m.path, copy: m.path }, { label: 'Content', value: m.content }, { label: 'Length', value: formatBytes(m.length) },
              { label: 'Partition spec id', value: m.partition_spec_id }, { label: 'Sequence number', value: m.sequence_number }, { label: 'Min sequence number', value: m.min_sequence_number },
              { label: 'Added in snapshot', value: m.added_snapshot_id }, { label: 'Added files', value: formatNumber(m.added_files_count) }, { label: 'Existing files', value: formatNumber(m.existing_files_count) },
              { label: 'Deleted files', value: formatNumber(m.deleted_files_count) }, { label: 'Added rows', value: formatNumber(m.added_rows_count) }, { label: 'Existing rows', value: formatNumber(m.existing_rows_count) },
              { label: 'Deleted rows', value: formatNumber(m.deleted_rows_count) }, { label: 'Key metadata', value: m.has_key_metadata ? 'encrypted' : 'none' },
              { label: 'First row id', value: m.first_row_id }, { label: 'Header format version', value: p.header.format_version },
            ]} />
            <Section title="Partition summaries" description="Per-partition-field value ranges recorded in the manifest list">
              {m.partitions.length === 0 ? <p className="text-sm text-muted-foreground">No partition summaries (unpartitioned or not recorded).</p> : (
                <SimpleTable caption="Partition summaries" dense rows={m.partitions} rowKey={(_, i) => i} columns={[
                  { key: 'i', header: '#', cell: (_r, i) => i }, { key: 'n', header: 'Contains null', cell: (r) => String(r.contains_null ?? '—') }, { key: 'nan', header: 'Contains NaN', cell: (r) => String(r.contains_nan ?? '—') },
                  { key: 'lo', header: 'Lower bound', cell: (r) => <span className="font-mono">{formatValue(r.lower_bound)}</span> }, { key: 'up', header: 'Upper bound', cell: (r) => <span className="font-mono">{formatValue(r.upper_bound)}</span> },
                ]} />
              )}
            </Section>
            <Button onClick={onOpenEntries}><FileSearch className="h-4 w-4" /> Browse {formatNumber(p.total)} entries</Button>
          </div>
        )
      }}
    </QueryBoundary>
  )
}

function FileView({ tableRef, path }: { tableRef: string; path: string }) {
  const actions = useFileActions(tableRef)
  const entry = useQuery({ queryKey: ['table', tableRef, 'file-entry', path], queryFn: () => filesApi.entry(tableRef, path) })
  const hist = useQuery({ queryKey: ['table', tableRef, 'file-history', path], queryFn: () => filesApi.history(tableRef, path) })
  return (
    <div className="space-y-4">
      <QueryBoundary query={entry}>
        {(e) => {
          const c = e.content as { snapshot_id?: number; sequence_number?: number; file_sequence_number?: number; status?: number; data_file?: Record<string, unknown> }
          const d = c.data_file ?? {}
          const type = d.content === 1 ? (path.endsWith('.puffin') ? 'deletion_vector' : 'position_delete') : d.content === 2 ? 'equality_delete' : 'data'
          return (
            <>
              <div className="flex flex-wrap items-center gap-2"><FileTypeBadge type={type} /><EntryStatusBadge status={['existing', 'added', 'deleted'][c.status ?? 0]} /></div>
              <KeyValue mono items={[
                { label: 'Path', value: path, copy: path }, { label: 'Format', value: String(d.file_format ?? '—') }, { label: 'Records', value: formatNumber(d.record_count as number) },
                { label: 'Size', value: formatBytes(d.file_size_in_bytes as number) }, { label: 'Partition', value: partitionLabel(d.partition as Record<string, unknown>) },
                { label: 'Added in snapshot', value: String(c.snapshot_id ?? '—') }, { label: 'Sequence / file sequence', value: `${c.sequence_number ?? '—'} / ${c.file_sequence_number ?? '—'}` },
                { label: 'Split offsets', value: JSON.stringify(d.split_offsets ?? []) }, { label: 'Equality ids', value: JSON.stringify(d.equality_ids ?? []) },
                { label: 'Referenced data file', value: String(d.referenced_data_file ?? '—') },
              ]} />
              <FileActionButtons path={path} fileType={type} actions={actions} />
            </>
          )
        }}
      </QueryBoundary>
      <Section title="Snapshots referencing this file">
        <QueryBoundary query={hist}>{(h) => (
          <div className="flex flex-wrap gap-1">{h.live_in_snapshots.map((s) => <Link key={s} className="rounded border px-1.5 py-0.5 font-mono text-xs text-primary hover:bg-accent" to={`/t/${encodeURIComponent(tableRef)}/snapshots/${s}`}>{s}</Link>)}
            {h.live_in_snapshots.length === 0 && <span className="text-sm text-muted-foreground">Not live in any snapshot.</span>}</div>
        )}</QueryBoundary>
      </Section>
      {actions.overlays}
    </div>
  )
}

function SimpleMeta({ children }: { children: React.ReactNode }) { return <div className="space-y-4">{children}</div> }

/** Center pane: details for the selected metadata node, by kind. */
export function NodeDetails({ tableRef, nodeId, onSelectNode }: { tableRef: string; nodeId: string; onSelectNode: (id: string) => void }) {
  const node: NodeRef = parseNodeId(nodeId)
  const overview = useTableOverview(tableRef)
  const setSnapshot = useSelectionStore((s) => s.setSnapshot)
  const base = `/t/${encodeURIComponent(tableRef)}`
  const t = overview.data?.table
  const heading = <h2 className="mb-3 flex items-center gap-2 text-base font-semibold"><GitCommit className="h-4 w-4 text-primary" aria-hidden />{nodeTitle(node)}</h2>
  const specs = useQuery({ queryKey: ['table', tableRef, 'partition-specs'], queryFn: () => tablesApi.partitionSpecs(tableRef), enabled: node.type === 'spec' || node.type === 'partition-specs' })
  const refs = useQuery({ queryKey: ['table', tableRef, 'refs'], queryFn: () => tablesApi.refs(tableRef), enabled: node.type === 'refs' || node.type === 'ref' })
  const stats = useQuery({ queryKey: ['table', tableRef, 'statistics'], queryFn: () => tablesApi.statistics(tableRef), enabled: node.type === 'statistics' || node.type === 'stats' })
  const versions = useQuery({ queryKey: ['table', tableRef, 'metadata-versions'], queryFn: () => tablesApi.metadataVersions(tableRef), enabled: node.type === 'metadata-json' || node.type === 'metadata-log' || node.type === 'metalog' })
  const snaps = useQuery({ queryKey: ['table', tableRef, 'snapshots', 'node', 0], queryFn: () => tablesApi.snapshots(tableRef, 0, 25), enabled: node.type === 'snapshots' })

  const openManifest = (m: Manifest, sid: string) => onSelectNode(`manifest:${sid}:${m.index}`)

  switch (node.type) {
    case 'table':
      return (
        <SimpleMeta>{heading}
          <QueryBoundary query={overview}>{(o) => (
            <>
              <KeyValue mono items={[{ label: 'Identifier', value: o.table.ident }, { label: 'Format', value: `${o.table.format} v${o.table.format_version}` }, { label: 'UUID', value: o.table.table_uuid }, { label: 'Location', value: o.table.location, copy: o.table.location },
                { label: 'Metadata file', value: o.table.metadata_location }, { label: 'Last updated', value: formatTs(o.table.last_updated_ms) }, { label: 'Snapshots', value: o.counters.snapshots }, { label: 'Data files', value: formatNumber(o.counters.data_files) }, { label: 'Delete files', value: formatNumber(o.counters.delete_files) }, { label: 'Size', value: formatBytes(o.counters.total_bytes) }, { label: 'Records', value: formatNumber(o.counters.total_records) }]} />
              <Button asChild variant="outline" size="sm"><Link to={base}>Open full overview</Link></Button>
            </>
          )}</QueryBoundary>
        </SimpleMeta>
      )
    case 'metadata':
      return <SimpleMeta>{heading}<p className="text-sm text-muted-foreground">Logical grouping of everything stored in the table's metadata.json: schemas, partition specs, sort orders, snapshots, refs, statistics and properties. Expand a branch in the tree, or select a node to inspect it.</p></SimpleMeta>
    case 'metadata-json':
    case 'metadata-log':
    case 'metalog':
      return (
        <SimpleMeta>{heading}
          <QueryBoundary query={versions}>{(v) => (
            <>
              <SimpleTable caption="Metadata versions" rows={v.items} rowKey={(x) => x.metadata_file} columns={[
                { key: 'f', header: 'metadata.json', cell: (x, index) => <button type="button" className="font-mono text-primary hover:underline" title={x.metadata_file} onClick={() => onSelectNode(x.current ? 'metadata-json' : `metalog:${index}`)}>{basename(x.metadata_file)}</button> }, { key: 't', header: 'Timestamp', cell: (x) => formatTs(x.timestamp_ms) },
                { key: 'c', header: '', cell: (x) => (x.current ? <Badge variant="success">current</Badge> : null) },
              ]} />
              <p className="text-xs text-muted-foreground">Select a metadata file to inspect its JSON in the right pane. Older files may no longer be present in storage.</p>
              <Button asChild size="sm" variant="outline"><Link to={`${base}/compare?tab=metadata`}>Diff two metadata versions</Link></Button>
            </>
          )}</QueryBoundary>
        </SimpleMeta>
      )
    case 'schemas':
      return <SimpleMeta>{heading}<Button asChild size="sm" variant="outline"><Link to={`${base}/schemas`}>Open Schemas page (history, compare)</Link></Button>{t && <SimpleTable caption="Schemas" rows={t.schemas} rowKey={(s) => s.schema_id} onRowClick={(s) => onSelectNode(`schema:${s.schema_id}`)} columns={[{ key: 'i', header: 'Schema id', cell: (s) => <span>{s.schema_id}{s.schema_id === t.current_schema_id && <Badge variant="success" className="ml-2">current</Badge>}</span> }, { key: 'n', header: 'Fields', align: 'right', cell: (s) => s.fields.length }]} />}</SimpleMeta>
    case 'schema': {
      const s = t?.schemas.find((x) => x.schema_id === node.index)
      return <SimpleMeta>{heading}{s ? <><div className="flex gap-2">{s.schema_id === t?.current_schema_id && <Badge variant="success">current</Badge>}<Badge variant="outline">identifier fields: {s.identifier_field_ids.join(', ') || 'none'}</Badge></div><SchemaFieldsTable fields={s.fields} /></> : <EmptyState title="Schema not found" />}</SimpleMeta>
    }
    case 'partition-specs':
    case 'spec':
      return (
        <SimpleMeta>{heading}
          <QueryBoundary query={specs}>{(sp) => (
            <SimpleTable caption="Partition specs" rows={node.type === 'spec' ? sp.items.filter((x) => x.spec_id === node.index) : sp.items} rowKey={(x) => x.spec_id} columns={[
              { key: 'i', header: 'Spec id', cell: (x) => <span>{x.spec_id}{x.default && <Badge variant="success" className="ml-2">default</Badge>}</span> },
              { key: 'f', header: 'Fields', cell: (x) => <span className="font-mono">{x.fields.map((f) => `${f.name}=${f.transform}(src ${f.source_id})`).join(', ') || 'unpartitioned'}</span> },
              { key: 's', header: 'First used', cell: (x) => (x.first_used_in_snapshot ? `${x.first_used_in_snapshot} · ${formatTs(x.first_used_ms)}` : '—') }, { key: 'w', header: 'Files written', align: 'right', cell: (x) => formatNumber(x.files_written) },
            ]} />
          )}</QueryBoundary>
        </SimpleMeta>
      )
    case 'sort-orders':
    case 'sortorder': {
      const orders = (t?.sort_orders ?? []).filter((o) => node.type === 'sort-orders' || o.order_id === (node as { index: number }).index)
      return <SimpleMeta>{heading}<SimpleTable caption="Sort orders" rows={orders} rowKey={(o) => o.order_id} columns={[{ key: 'i', header: 'Order id', cell: (o) => <span>{o.order_id}{o.order_id === t?.default_sort_order_id && <Badge variant="success" className="ml-2">default</Badge>}</span> }, { key: 'f', header: 'Fields', cell: (o) => <span className="font-mono">{o.fields.map((f) => `${f.transform}(src ${f.source_id}) ${f.direction} ${f.null_order}`).join(', ') || 'unsorted'}</span> }]} /></SimpleMeta>
    }
    case 'snapshots':
      return (
        <SimpleMeta>{heading}
          <QueryBoundary query={snaps}>{(p) => (
            <>
              <SimpleTable caption="Latest snapshots" rows={p.items} rowKey={(s) => s.version_id} onRowClick={(s) => onSelectNode(`snapshot:${s.version_id}`)} columns={[
                { key: 'i', header: 'Snapshot', cell: (s) => <span className="font-mono">{s.version_id}{s.is_current && <Badge variant="success" className="ml-2">current</Badge>}</span> }, { key: 'o', header: 'Operation', cell: (s) => <OperationBadge op={s.operation} /> },
                { key: 't', header: 'Committed', cell: (s) => formatTs(s.timestamp_ms) }, { key: 'r', header: 'Total records', align: 'right', cell: (s) => formatNumber(s.total_records) },
              ]} />
              <Button asChild size="sm" variant="outline"><Link to={`${base}/snapshots`}>Open Snapshots page ({p.total})</Link></Button>
            </>
          )}</QueryBoundary>
        </SimpleMeta>
      )
    case 'snapshot':
      return <SimpleMeta>{heading}<SnapshotDetailPanel tableRef={tableRef} snapshotId={node.snapshotId} onOpenManifest={(m) => openManifest(m, node.snapshotId)} /><Button size="sm" variant="outline" onClick={() => setSnapshot(tableRef, node.snapshotId)}>Use this snapshot everywhere</Button></SimpleMeta>
    case 'mlist':
      return <SimpleMeta>{heading}<ManifestsTable tableRef={tableRef} snapshotId={node.snapshotId} onOpen={(m) => openManifest(m, node.snapshotId)} /></SimpleMeta>
    case 'manifest':
      return <SimpleMeta>{heading}<ManifestView tableRef={tableRef} snapshotId={node.snapshotId} index={node.index} onOpenEntries={() => onSelectNode(`entries:${node.snapshotId}:${node.index}`)} /></SimpleMeta>
    case 'entries':
      return <SimpleMeta>{heading}<EntriesView tableRef={tableRef} snapshotId={node.snapshotId} index={node.index} /></SimpleMeta>
    case 'file':
      return <SimpleMeta>{heading}<FileView tableRef={tableRef} path={node.value} /></SimpleMeta>
    case 'refs':
    case 'ref':
      return (
        <SimpleMeta>{heading}
          <QueryBoundary query={refs}>{(r) => (
            <SimpleTable caption="Refs" rows={node.type === 'ref' ? r.items.filter((x) => x.name === node.value) : r.items} rowKey={(x) => x.name} columns={[
              { key: 'n', header: 'Name', cell: (x) => <RefBadge name={x.name} kind={x.kind} /> }, { key: 's', header: 'Snapshot', cell: (x) => <button className="font-mono text-primary hover:underline" onClick={() => onSelectNode(`snapshot:${x.version_id}`)}>{x.version_id}</button> },
              { key: 'a', header: 'Max ref age (ms)', align: 'right', cell: (x) => formatValue(x.max_ref_age_ms) }, { key: 'm', header: 'Max snapshot age (ms)', align: 'right', cell: (x) => formatValue(x.max_snapshot_age_ms) }, { key: 'k', header: 'Min snapshots to keep', align: 'right', cell: (x) => formatValue(x.min_snapshots_to_keep) },
            ]} />
          )}</QueryBoundary>
        </SimpleMeta>
      )
    case 'statistics':
    case 'stats':
      return (
        <SimpleMeta>{heading}
          <QueryBoundary query={stats}>{(s) => (
            <>
              <SimpleTable caption="Statistics files" rows={s.statistics.filter((x) => node.type === 'statistics' || String(x['snapshot-id']) === (node as { value: string }).value)} rowKey={(x) => x['statistics-path']} columns={[
                { key: 'p', header: 'Path', cell: (x) => <span className="font-mono" title={x['statistics-path']}>{basename(x['statistics-path'])}</span> }, { key: 's', header: 'Snapshot', cell: (x) => <span className="font-mono">{x['snapshot-id']}</span> },
                { key: 'z', header: 'Size', align: 'right', cell: (x) => formatBytes(x['file-size-in-bytes']) }, { key: 'b', header: 'Blobs', cell: (x) => x['blob-metadata'].map((b) => b.type).join(', ') },
              ]} />
              <p className="text-xs text-muted-foreground">Use the Schemas page → Statistics to open the Puffin inspector for a statistics file.</p>
            </>
          )}</QueryBoundary>
        </SimpleMeta>
      )
    case 'properties':
      return <SimpleMeta>{heading}{t && <SimpleTable caption="Properties" dense rows={Object.entries(t.properties)} rowKey={([k]) => k} columns={[{ key: 'k', header: 'Key', cell: ([k]) => <span className="font-mono">{k}</span> }, { key: 'v', header: 'Value', cell: ([, v]) => <span className="font-mono">{v}</span> }]} />}</SimpleMeta>
    case 'prop':
      return <SimpleMeta>{heading}<KeyValue mono items={[{ label: 'Key', value: node.value }, { label: 'Value', value: t?.properties[node.value] ?? '—' }]} /></SimpleMeta>
    case 'snapshot-log':
    case 'snaplog':
      return <SimpleMeta>{heading}<p className="text-sm text-muted-foreground">The snapshot log records every change of the current snapshot, in order. See the raw JSON pane for entries; the Snapshots page shows the same history as a graph.</p><Button asChild size="sm" variant="outline"><Link to={`${base}/snapshots`}>Open Snapshots page</Link></Button></SimpleMeta>
    default:
      return <EmptyState title="No detail view for this node" description="Use the raw JSON inspector on the right." />
  }
}
