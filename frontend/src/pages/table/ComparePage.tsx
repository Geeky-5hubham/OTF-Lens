import * as React from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { Download, X } from 'lucide-react'
import { diffApi, tablesApi } from '@/api'
import type { MetadataDiff, SnapshotDiff, TableComparison } from '@/api/types'
import { Badge, type BadgeVariant } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { CopyLinkButton, PageHeader, Section, StatCard } from '@/components/common/blocks'
import { EntryStatusBadge } from '@/components/common/badges'
import { EmptyState, ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { ChartCard } from '@/components/charts/Chart'
import { useSnapshotOptions } from '@/features/SnapshotPicker'
import { SchemaChangesTable } from '@/pages/table/SchemasPage'
import { tableLabelFromRef, useFavorites, useRecents, useTableOverview, useTableRef } from '@/hooks/useTable'
import { toastApiError } from '@/lib/errors'
import { basename, formatBytes, formatNumber, formatTs, formatValue, partitionLabel } from '@/lib/utils'
import { useSelectionStore, usePermission } from '@/stores'
import type { FileRef } from '@/api/types'

function FileList({ items, caption }: { items: FileRef[]; caption: string }) {
  return (
    <SimpleTable caption={caption} dense empty="None." rows={items} rowKey={(f, i) => `${f.path}-${i}`} columns={[
      { key: 'p', header: 'File', cell: (f) => <span className="font-mono" title={f.path}>{basename(f.path)}</span> }, { key: 't', header: 'Type', cell: (f) => f.file_type }, { key: 'pt', header: 'Partition', cell: (f) => <span className="font-mono">{partitionLabel(f.partition)}</span> },
      { key: 'r', header: 'Records', align: 'right', cell: (f) => formatNumber(f.record_count) }, { key: 'z', header: 'Size', align: 'right', cell: (f) => formatBytes(f.size_bytes) }, { key: 's', header: 'Entry', cell: (f) => <EntryStatusBadge status={f.status} /> },
    ]} />
  )
}

function SnapshotDiffView({ d, tableRef }: { d: SnapshotDiff; tableRef: string }) {
  const canExport = usePermission('downloads:files')
  const changes = Object.entries(d.summary_changes)
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <StatCard label="Record delta" value={`${d.record_delta >= 0 ? '+' : ''}${formatNumber(d.record_delta)}`} tone={d.record_delta < 0 ? 'warning' : 'default'} />
        <StatCard label="Byte delta" value={`${d.bytes_delta >= 0 ? '+' : ''}${formatBytes(Math.abs(d.bytes_delta))}`} />
        <StatCard label="Added data files" value={formatNumber(d.added_files.length)} /><StatCard label="Removed data files" value={formatNumber(d.removed_files.length)} />
        <StatCard label="Delete files +/−" value={`${d.added_delete_files.length} / ${d.removed_delete_files.length}`} />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {d.spec_changed && <Badge variant="warning">partition spec changed</Badge>}{d.sort_order_changed && <Badge variant="warning">sort order changed</Badge>}{d.truncated && <Badge variant="warning">file lists truncated</Badge>}
        {canExport && <Button asChild size="sm" variant="outline" className="ml-auto"><a href={diffApi.snapshotsExportUrl(tableRef, d.from_id, d.to_id)} download><Download className="h-3.5 w-3.5" /> Export diff JSON</a></Button>}
      </div>
      <Section title="Summary changes"><SimpleTable caption="Summary changes" dense empty="No summary differences." rows={changes} rowKey={([k]) => k} columns={[{ key: 'k', header: 'Key', cell: ([k]) => <span className="font-mono">{k}</span> }, { key: 'f', header: `From ${d.from_id}`, cell: ([, v]) => <span className="font-mono">{v.from ?? '—'}</span> }, { key: 't', header: `To ${d.to_id}`, cell: ([, v]) => <span className="font-mono">{v.to ?? '—'}</span> }]} /></Section>
      <Section title="Schema changes"><SchemaChangesTable items={d.schema_changes} /></Section>
      <div className="grid gap-4 xl:grid-cols-2">
        <Section title={`Added files (${d.added_files.length})`}><FileList items={d.added_files} caption="Added files" /></Section>
        <Section title={`Removed files (${d.removed_files.length})`}><FileList items={d.removed_files} caption="Removed files" /></Section>
      </div>
      <Section title="Replaced files by partition" description="Partitions where files were both removed and added (rewrite/overwrite)">
        <SimpleTable caption="Replaced files" dense empty="No partitions had both removals and additions." rows={d.replaced_files} rowKey={(r) => r.partition} columns={[{ key: 'p', header: 'Partition', cell: (r) => <span className="font-mono">{r.partition}</span> }, { key: 'r', header: 'Removed', align: 'right', cell: (r) => r.removed_files }, { key: 'a', header: 'Added', align: 'right', cell: (r) => r.added_files }]} />
      </Section>
      <div className="grid gap-4 xl:grid-cols-2">
        <Section title={`Added delete files (${d.added_delete_files.length})`}><FileList items={d.added_delete_files} caption="Added delete files" /></Section>
        <Section title={`Removed delete files (${d.removed_delete_files.length})`}><FileList items={d.removed_delete_files} caption="Removed delete files" /></Section>
      </div>
      {(Object.keys(d.property_changes).length > 0 || d.ref_changes.length > 0) && (
        <Section title="Properties & refs"><pre className="overflow-auto text-xs">{JSON.stringify({ property_changes: d.property_changes, ref_changes: d.ref_changes }, null, 2)}</pre></Section>
      )}
      <Section title="Totals"><pre className="overflow-auto text-xs">{JSON.stringify(d.totals, null, 2)}</pre></Section>
    </div>
  )
}

function SnapshotDiffTab({ tableRef }: { tableRef: string }) {
  const [sp, setSp] = useSearchParams()
  const selected = useSelectionStore((s) => s.snapshotByTable[tableRef] ?? null)
  const opts = useSnapshotOptions(tableRef)
  const items = opts.data?.items ?? []
  const to = sp.get('to') ?? selected ?? items.find((s) => s.is_current)?.version_id ?? ''
  const defFrom = items.find((s) => s.version_id === to)?.parent_id ?? items[items.length - 1]?.version_id ?? ''
  const from = sp.get('from') ?? defFrom
  const set = (k: string, v: string) => { const n = new URLSearchParams(sp); n.set(k, v); setSp(n, { replace: true }) }
  const q = useQuery({ queryKey: ['table', tableRef, 'diff', 'snapshots', from, to], queryFn: () => diffApi.snapshots(tableRef, from, to), enabled: !!from && !!to })
  const options = (
    <>{items.map((s) => <option key={s.version_id} value={s.version_id}>{s.version_id} · {s.operation} · {formatTs(s.timestamp_ms).slice(0, 16)}</option>)}</>
  )
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div><label htmlFor="d-from" className="mb-1 block text-xs text-muted-foreground">From (base)</label><Select id="d-from" className="w-72 text-xs" value={from} onChange={(e) => set('from', e.target.value)}>{options}</Select></div>
        <div><label htmlFor="d-to" className="mb-1 block text-xs text-muted-foreground">To (compare)</label><Select id="d-to" className="w-72 text-xs" value={to} onChange={(e) => set('to', e.target.value)}>{options}</Select></div>
        <Button size="sm" variant="outline" onClick={() => { set('from', to); set('to', from) }}>Swap</Button>
      </div>
      {opts.isPending ? <LoadingBlock /> : !from || !to ? <EmptyState title="Pick two snapshots" /> : q.isPending ? <LoadingBlock rows={6} /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : <SnapshotDiffView d={q.data} tableRef={tableRef} />}
    </div>
  )
}

const CHANGE_VARIANT: Record<string, BadgeVariant> = { added: 'success', removed: 'destructive', changed: 'warning' }

export function groupChanges(changes: MetadataDiff['changes']): { key: string; items: MetadataDiff['changes'] }[] {
  const m = new Map<string, MetadataDiff['changes']>()
  for (const c of changes) {
    const key = c.path.split(/[.[]/)[0] || c.path
    m.set(key, [...(m.get(key) ?? []), c])
  }
  return [...m.entries()].map(([key, items]) => ({ key, items }))
}

function MetadataDiffTab({ tableRef }: { tableRef: string }) {
  const versions = useQuery({ queryKey: ['table', tableRef, 'metadata-versions'], queryFn: () => tablesApi.metadataVersions(tableRef) })
  const [sp, setSp] = useSearchParams()
  const items = versions.data?.items ?? []
  const to = sp.get('mto') ?? items[items.length - 1]?.metadata_file ?? ''
  const from = sp.get('mfrom') ?? items[0]?.metadata_file ?? ''
  const set = (k: string, v: string) => { const n = new URLSearchParams(sp); n.set(k, v); setSp(n, { replace: true }) }
  const q = useQuery({ queryKey: ['table', tableRef, 'diff', 'metadata', from, to], queryFn: () => diffApi.metadata(tableRef, from, to), enabled: !!from && !!to && from !== to })
  const opts = <>{items.map((v) => <option key={v.metadata_file} value={v.metadata_file}>{basename(v.metadata_file)} · {formatTs(v.timestamp_ms).slice(0, 16)}{v.current ? ' · current' : ''}</option>)}</>
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div><label htmlFor="m-from" className="mb-1 block text-xs text-muted-foreground">From metadata.json</label><Select id="m-from" className="w-80 text-xs" value={from} onChange={(e) => set('mfrom', e.target.value)}>{opts}</Select></div>
        <div><label htmlFor="m-to" className="mb-1 block text-xs text-muted-foreground">To metadata.json</label><Select id="m-to" className="w-80 text-xs" value={to} onChange={(e) => set('mto', e.target.value)}>{opts}</Select></div>
      </div>
      {versions.isPending ? <LoadingBlock /> : from === to ? <EmptyState title="Choose two different versions" /> : q.isPending ? <LoadingBlock rows={5} /> : q.isError ? <ErrorPanel error={q.error} /> : <MetadataDiffView d={q.data} />}
    </div>
  )
}

export function MetadataDiffView({ d }: { d: MetadataDiff }) {
  const groups = groupChanges(d.changes)
  return (
    <div className="space-y-4">
      <div className="grid gap-3 md:grid-cols-4">
        <StatCard label="Changes" value={d.change_count} hint={d.truncated ? 'list truncated' : undefined} /><StatCard label="Snapshots added" value={d.snapshots_added.length} /><StatCard label="Snapshots removed" value={d.snapshots_removed.length} tone={d.snapshots_removed.length ? 'warning' : 'default'} />
        <StatCard label="Current snapshot" value={`${formatValue(d.current_snapshot.from)} → ${formatValue(d.current_snapshot.to)}`} />
      </div>
      <Section title="Schema changes"><SchemaChangesTable items={d.schema_changes} /></Section>
      <Section title="Change tree" description="Grouped by top-level metadata.json key">
        <div className="space-y-2">{groups.map((g) => (
          <details key={g.key} className="rounded-md border" open={groups.length <= 6}>
            <summary className="cursor-pointer px-3 py-2 text-sm font-medium">{g.key} <span className="text-muted-foreground">({g.items.length})</span></summary>
            <div className="p-2"><SimpleTable caption={`Changes in ${g.key}`} dense rows={g.items} rowKey={(c, i) => `${c.path}-${i}`} columns={[
              { key: 'c', header: 'Change', cell: (c) => <Badge variant={CHANGE_VARIANT[c.change] ?? 'secondary'}>{c.change}</Badge> }, { key: 'p', header: 'Path', cell: (c) => <span className="font-mono">{c.path}</span> },
              { key: 'o', header: 'Old', cell: (c) => <span className="break-all font-mono text-destructive/90">{c.change === 'added' ? '' : formatValue(c.old)}</span> }, { key: 'n', header: 'New', cell: (c) => <span className="break-all font-mono text-success">{c.change === 'removed' ? '' : formatValue(c.new)}</span> },
            ]} /></div>
          </details>
        ))}</div>
        {d.change_count === 0 && <p className="text-sm text-muted-foreground">The two versions are identical.</p>}
      </Section>
    </div>
  )
}

function Matrix({ labels, rows, caption }: { labels: string[]; rows: { key: string; values: (string | number | null)[]; identical?: boolean }[]; caption: string }) {
  return (
    <SimpleTable caption={caption} dense empty="Nothing to compare." rows={rows} rowKey={(r) => r.key} columns={[
      { key: 'k', header: '', cell: (r) => <span className="font-mono font-medium">{r.key}</span> },
      ...labels.map((l, i) => ({ key: l, header: l, cell: (r: (typeof rows)[number]) => (r.values[i] == null ? <span className="text-muted-foreground">—</span> : <span className={`font-mono ${r.identical === false ? 'text-warning' : ''}`}>{String(r.values[i])}</span>) })),
    ]} />
  )
}

export function MultiTableView({ c }: { c: TableComparison }) {
  const labels = c.labels
  const T = (l: string) => c.tables[l]
  const hist = c.tables[labels[0]]?.size_histogram ?? []
  const histOption = {
    tooltip: { trigger: 'axis' }, legend: { data: labels }, grid: { left: 50, right: 20, top: 40, bottom: 40 }, xAxis: { type: 'category', data: hist.map((b) => b.bucket) }, yAxis: { type: 'value', name: 'Files' },
    series: labels.map((l) => ({ name: l, type: 'bar', data: T(l).size_histogram.map((b) => b.files) })),
  }
  const colNames = [...new Set(labels.flatMap((l) => Object.keys(T(l).column_bounds)))]
  return (
    <div className="space-y-4">
      <Section title="Totals"><Matrix caption="Totals" labels={labels} rows={[
        { key: 'format version', values: labels.map((l) => T(l).format_version) }, { key: 'snapshots', values: labels.map((l) => T(l).snapshots) }, { key: 'records', values: labels.map((l) => formatNumber(T(l).total_records)) },
        { key: 'bytes', values: labels.map((l) => formatBytes(T(l).total_bytes)) }, { key: 'data files', values: labels.map((l) => formatNumber(T(l).data_files)) }, { key: 'avg file size', values: labels.map((l) => formatBytes(T(l).avg_file_bytes)) },
        { key: 'location', values: labels.map((l) => T(l).location) },
      ]} /></Section>
      <Section title="Schema matrix" description="Columns by table; amber = differs"><Matrix caption="Schema matrix" labels={labels} rows={c.schema.map((s) => ({ key: s.column, identical: s.identical, values: labels.map((l) => s.types[l] ?? null) }))} /></Section>
      <Section title="Properties matrix"><Matrix caption="Properties matrix" labels={labels} rows={c.properties.map((p) => ({ key: p.key, identical: p.identical, values: labels.map((l) => p.values[l] ?? null) }))} /></Section>
      <Section title="Partition specs & sort orders"><Matrix caption="Partition specs" labels={labels} rows={[{ key: 'partition spec', values: labels.map((l) => T(l).partition_spec.join(', ') || 'unpartitioned') }, { key: 'sort order', values: labels.map((l) => T(l).sort_order.join(', ') || 'unsorted') }]} /></Section>
      <ChartCard title="File-size histograms" option={histOption} summary={labels.map((l) => `${l}: ${formatNumber(T(l).data_files)} files`).join(' · ')}
        table={{ headers: ['Bucket', ...labels], rows: hist.map((b, i) => [b.bucket, ...labels.map((l) => T(l).size_histogram[i]?.files ?? 0)]) }} />
      <Section title="Files per partition"><Matrix caption="Files per partition" labels={labels} rows={[{ key: 'partitions', values: labels.map((l) => T(l).files_per_partition.partitions) }, { key: 'max files / partition', values: labels.map((l) => T(l).files_per_partition.max) }, { key: 'avg files / partition', values: labels.map((l) => T(l).files_per_partition.avg.toFixed(2)) }]} /></Section>
      <Section title="Column bounds"><Matrix caption="Column bounds" labels={labels} rows={colNames.map((n) => ({ key: n, values: labels.map((l) => { const b = T(l).column_bounds[n]; return b ? `${formatValue(b.min)} … ${formatValue(b.max)}` : null }) }))} /></Section>
    </div>
  )
}

function MultiTableTab({ tableRef }: { tableRef: string }) {
  const favs = useFavorites()
  const recents = useRecents()
  const overview = useTableOverview(tableRef)
  const [refs, setRefs] = React.useState<string[]>([tableRef])
  const known = React.useMemo(() => {
    const m = new Map<string, string>([[tableRef, overview.data?.table.ident ?? tableLabelFromRef(tableRef)]])
    favs.data?.forEach((f) => m.set(f.table_ref, f.label ?? tableLabelFromRef(f.table_ref)))
    recents.data?.forEach((f) => m.set(f.table_ref, f.label ?? tableLabelFromRef(f.table_ref)))
    return m
  }, [favs.data, recents.data, tableRef, overview.data])
  const cmp = useMutation({ mutationFn: () => diffApi.tables(refs), onError: (e) => toastApiError(e, 'Comparison failed') })
  return (
    <div className="space-y-4">
      <Section title="Tables to compare" description="Pick 2–5 tables (current table, favorites and recents).">
        <div className="flex flex-wrap items-center gap-2">
          {refs.map((r) => <Badge key={r} variant="info" className="gap-1.5 py-1">{known.get(r) ?? tableLabelFromRef(r)}{r !== tableRef && <button type="button" aria-label={`Remove ${known.get(r)}`} onClick={() => setRefs((x) => x.filter((y) => y !== r))}><X className="h-3 w-3" /></button>}</Badge>)}
          {refs.length < 5 && (
            <Select aria-label="Add table" className="h-8 w-60 text-xs" value="" onChange={(e) => e.target.value && setRefs((x) => [...x, e.target.value])}>
              <option value="">Add a table…</option>{[...known.entries()].filter(([r]) => !refs.includes(r)).map(([r, l]) => <option key={r} value={r}>{l}</option>)}
            </Select>
          )}
          <Button onClick={() => cmp.mutate()} disabled={refs.length < 2} loading={cmp.isPending}>Compare {refs.length} tables</Button>
        </div>
      </Section>
      {cmp.isError && <ErrorPanel error={cmp.error} />}
      {cmp.data && <MultiTableView c={cmp.data} />}
    </div>
  )
}

export default function ComparePage() {
  const ref = useTableRef()
  const [sp, setSp] = useSearchParams()
  const tab = sp.get('tab') ?? 'snapshots'
  return (
    <div className="space-y-4 p-4">
      <PageHeader title="Comparisons" description="Diff two snapshots, two metadata.json versions, or compare up to five tables side by side." actions={<CopyLinkButton />} />
      <Tabs value={tab} onValueChange={(v) => { const n = new URLSearchParams(sp); n.set('tab', v); setSp(n, { replace: true }) }}>
        <TabsList><TabsTrigger value="snapshots">Snapshot diff</TabsTrigger><TabsTrigger value="metadata">Metadata JSON diff</TabsTrigger><TabsTrigger value="tables">Multi-table</TabsTrigger></TabsList>
        <TabsContent value="snapshots"><SnapshotDiffTab tableRef={ref} /></TabsContent>
        <TabsContent value="metadata"><MetadataDiffTab tableRef={ref} /></TabsContent>
        <TabsContent value="tables"><MultiTableTab tableRef={ref} /></TabsContent>
      </Tabs>
    </div>
  )
}
