import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { ArrowRight, Microscope } from 'lucide-react'
import { tablesApi } from '@/api'
import type { FieldChange, SchemaCompareRow } from '@/api/types'
import { Badge, type BadgeVariant } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { PageHeader, Section } from '@/components/common/blocks'
import { RefBadge } from '@/components/common/badges'
import { EmptyState, QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { FileInspectorDrawer } from '@/features/files/Inspectors'
import { SchemaFieldsTable } from '@/features/metadata/NodeDetails'
import { useTableOverview, useTableRef } from '@/hooks/useTable'
import { basename, formatBytes, formatNumber, formatTs, formatValue } from '@/lib/utils'

const CHANGE_VARIANT: Record<string, BadgeVariant> = { added: 'success', dropped: 'destructive', renamed: 'info', retyped: 'warning', required_changed: 'warning', doc_changed: 'muted' }

function ChangeCell({ c }: { c: FieldChange }) {
  return (
    <span className="font-mono">
      {c.change === 'renamed' && <>{c.old_name} <ArrowRight className="inline h-3 w-3" /> {c.new_name}</>}
      {c.change === 'retyped' && <>{c.new_name ?? c.old_name}: {c.old_type} <ArrowRight className="inline h-3 w-3" /> {c.new_type}</>}
      {c.change === 'added' && <>{c.new_name}: {c.new_type}</>}
      {c.change === 'dropped' && <>{c.old_name}: {c.old_type}</>}
      {!['renamed', 'retyped', 'added', 'dropped'].includes(c.change) && <>{c.new_name ?? c.old_name}</>}
    </span>
  )
}

export function SchemaChangesTable({ items, tableRef }: { items: FieldChange[]; tableRef?: string }) {
  return (
    <SimpleTable caption="Schema changes" rows={items} rowKey={(c, i) => `${c.field_id}-${c.change}-${i}`} empty="No schema changes recorded." columns={[
      { key: 'c', header: 'Change', cell: (c) => <Badge variant={CHANGE_VARIANT[c.change] ?? 'secondary'}>{c.change.replace('_', ' ')}</Badge> },
      { key: 'f', header: 'Field id', align: 'right', cell: (c) => c.field_id },
      { key: 'd', header: 'Detail', cell: (c) => <ChangeCell c={c} /> },
      { key: 'on', header: 'Old name / type', cell: (c) => <span className="font-mono text-muted-foreground">{c.old_name ?? '—'} / {c.old_type ?? '—'}</span> },
      { key: 'nn', header: 'New name / type', cell: (c) => <span className="font-mono">{c.new_name ?? '—'} / {c.new_type ?? '—'}</span> },
      { key: 's', header: 'Snapshot', cell: (c) => <span className="font-mono">{c.version_id ?? '—'}{tableRef ? '' : ''}</span> },
      { key: 't', header: 'Timestamp', cell: (c) => formatTs(c.timestamp_ms) }, { key: 'sc', header: 'Schema id', align: 'right', cell: (c) => c.schema_id ?? '—' },
    ]} />
  )
}

const STATE_VARIANT: Record<string, BadgeVariant> = { same: 'muted', added: 'success', removed: 'destructive', changed: 'warning', renamed: 'info', retyped: 'warning' }

function CompareView({ tableRef, ids, current }: { tableRef: string; ids: number[]; current: number | null }) {
  const [left, setLeft] = React.useState(ids[0] ?? 0)
  const [right, setRight] = React.useState(current ?? ids[ids.length - 1] ?? 0)
  const q = useQuery({ queryKey: ['table', tableRef, 'schema-compare', left, right], queryFn: () => tablesApi.schemaCompare(tableRef, left, right) })
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label="Left schema" className="h-8 w-36 text-xs" value={left} onChange={(e) => setLeft(Number(e.target.value))}>{ids.map((i) => <option key={i} value={i}>Schema {i}</option>)}</Select>
        <ArrowRight className="h-4 w-4" aria-hidden />
        <Select aria-label="Right schema" className="h-8 w-36 text-xs" value={right} onChange={(e) => setRight(Number(e.target.value))}>{ids.map((i) => <option key={i} value={i}>Schema {i}</option>)}</Select>
      </div>
      <QueryBoundary query={q}>
        {(d) => (
          <SimpleTable caption="Schema side-by-side comparison" dense rows={d.rows} rowKey={(r: SchemaCompareRow) => r.field_id} columns={[
            { key: 'f', header: 'Field id', align: 'right', cell: (r) => r.field_id }, { key: 's', header: 'State', cell: (r) => <Badge variant={STATE_VARIANT[r.state] ?? 'secondary'}>{r.state}</Badge> },
            { key: 'l', header: `Schema ${d.left}`, cell: (r) => r.left ? <span className="font-mono">{r.left.name}: {r.left.type}{r.left.required ? ' (req)' : ''}</span> : <span className="text-muted-foreground">—</span> },
            { key: 'r', header: `Schema ${d.right}`, cell: (r) => r.right ? <span className="font-mono">{r.right.name}: {r.right.type}{r.right.required ? ' (req)' : ''}</span> : <span className="text-muted-foreground">—</span> },
          ]} />
        )}
      </QueryBoundary>
    </div>
  )
}

export default function SchemasPage() {
  const ref = useTableRef()
  const [sp, setSp] = useSearchParams()
  const tab = sp.get('tab') ?? 'schemas'
  const overview = useTableOverview(ref)
  const schemas = useQuery({ queryKey: ['table', ref, 'schemas'], queryFn: () => tablesApi.schemas(ref) })
  const history = useQuery({ queryKey: ['table', ref, 'schemas', 'history'], queryFn: () => tablesApi.schemaHistory(ref) })
  const specs = useQuery({ queryKey: ['table', ref, 'partition-specs'], queryFn: () => tablesApi.partitionSpecs(ref) })
  const orders = useQuery({ queryKey: ['table', ref, 'sort-orders'], queryFn: () => tablesApi.sortOrders(ref) })
  const refs = useQuery({ queryKey: ['table', ref, 'refs'], queryFn: () => tablesApi.refs(ref) })
  const stats = useQuery({ queryKey: ['table', ref, 'statistics'], queryFn: () => tablesApi.statistics(ref) })
  const [puffin, setPuffin] = React.useState<string | null>(null)
  const [pick, setPick] = React.useState<number | null>(null)
  const t = overview.data?.table

  return (
    <div className="space-y-4 p-4">
      <PageHeader title="Schemas & layout" description="Schema evolution keyed by stable field ids, partition spec and sort order history, refs and Puffin statistics." />
      <Tabs value={tab} onValueChange={(v) => { const n = new URLSearchParams(sp); n.set('tab', v); setSp(n, { replace: true }) }}>
        <TabsList className="flex-wrap"><TabsTrigger value="schemas">Schemas</TabsTrigger><TabsTrigger value="evolution">Evolution</TabsTrigger><TabsTrigger value="compare">Compare</TabsTrigger><TabsTrigger value="specs">Partition specs</TabsTrigger><TabsTrigger value="sort">Sort orders</TabsTrigger><TabsTrigger value="refs">Refs</TabsTrigger><TabsTrigger value="stats">Statistics (Puffin)</TabsTrigger></TabsList>
        <TabsContent value="schemas" className="space-y-3">
          <QueryBoundary query={schemas}>{(d) => (
            <>
              <div className="flex flex-wrap gap-1.5">{d.items.map((s) => <Button key={s.schema_id} size="sm" variant={(pick ?? d.current_schema_id) === s.schema_id ? 'default' : 'outline'} onClick={() => setPick(s.schema_id)}>Schema {s.schema_id}{s.schema_id === d.current_schema_id ? ' (current)' : ''}</Button>)}</div>
              {d.items.filter((s) => s.schema_id === (pick ?? d.current_schema_id)).map((s) => <Section key={s.schema_id} title={`Schema ${s.schema_id}`} description={`${s.fields.length} top-level fields · identifier fields: ${s.identifier_field_ids.join(', ') || 'none'}`}><SchemaFieldsTable fields={s.fields} /></Section>)}
            </>
          )}</QueryBoundary>
        </TabsContent>
        <TabsContent value="evolution"><Section title="Evolution timeline" description="Added, renamed, retyped and dropped fields, matched by field id"><QueryBoundary query={history}>{(h) => <SchemaChangesTable items={h.items} tableRef={ref} />}</QueryBoundary></Section></TabsContent>
        <TabsContent value="compare"><Section title="Side-by-side comparison"><QueryBoundary query={schemas}>{(d) => d.items.length < 2 ? <EmptyState title="Only one schema" description="This table has no schema evolution to compare." /> : <CompareView tableRef={ref} ids={d.items.map((s) => s.schema_id)} current={d.current_schema_id} />}</QueryBoundary></Section></TabsContent>
        <TabsContent value="specs"><Section title="Partition spec history" description="Which spec was used first, and how many files each spec wrote"><QueryBoundary query={specs}>{(d) => (
          <SimpleTable caption="Partition spec history" rows={d.items} rowKey={(s) => s.spec_id} columns={[
            { key: 'i', header: 'Spec', cell: (s) => <span>{s.spec_id}{s.default && <Badge variant="success" className="ml-2">default</Badge>}</span> },
            { key: 'f', header: 'Fields', cell: (s) => <span className="font-mono">{s.fields.map((f) => `${f.name} = ${f.transform}(source ${f.source_id})`).join(', ') || 'unpartitioned'}</span> },
            { key: 's', header: 'First used in', cell: (s) => <span className="font-mono">{s.first_used_in_snapshot ?? '—'}</span> }, { key: 't', header: 'First used at', cell: (s) => formatTs(s.first_used_ms) },
            { key: 'w', header: 'Files written', align: 'right', cell: (s) => formatNumber(s.files_written) },
          ]} />
        )}</QueryBoundary></Section></TabsContent>
        <TabsContent value="sort"><Section title="Sort orders"><QueryBoundary query={orders}>{(d) => (
          <SimpleTable caption="Sort orders" rows={d.items} rowKey={(o) => o.order_id} columns={[
            { key: 'i', header: 'Order', cell: (o) => <span>{o.order_id}{o.order_id === d.default_sort_order_id && <Badge variant="success" className="ml-2">default</Badge>}</span> },
            { key: 'f', header: 'Fields', cell: (o) => <span className="font-mono">{o.fields.map((f) => `${f.transform}(source ${f.source_id}) ${f.direction} ${f.null_order}`).join(', ') || 'unsorted'}</span> },
          ]} />
        )}</QueryBoundary></Section></TabsContent>
        <TabsContent value="refs"><Section title="Branches and tags"><QueryBoundary query={refs}>{(d) => (
          <SimpleTable caption="Refs" rows={d.items} rowKey={(r) => r.name} columns={[
            { key: 'n', header: 'Ref', cell: (r) => <RefBadge name={r.name} kind={r.kind} /> }, { key: 's', header: 'Snapshot', cell: (r) => <span className="font-mono">{r.version_id}</span> },
            { key: 'a', header: 'Max ref age (ms)', align: 'right', cell: (r) => formatValue(r.max_ref_age_ms) }, { key: 'm', header: 'Max snapshot age (ms)', align: 'right', cell: (r) => formatValue(r.max_snapshot_age_ms) },
            { key: 'k', header: 'Min snapshots to keep', align: 'right', cell: (r) => formatValue(r.min_snapshots_to_keep) },
          ]} />
        )}</QueryBoundary></Section></TabsContent>
        <TabsContent value="stats"><Section title="Statistics files" description="Puffin files with table or column statistics (e.g. NDV sketches). Open one to inspect its footer and blobs."><QueryBoundary query={stats}>{(d) => (
          <div className="space-y-3">
            <SimpleTable caption="Statistics files" empty="No statistics files are registered." rows={d.statistics} rowKey={(s) => s['statistics-path']} columns={[
              { key: 'p', header: 'File', cell: (s) => <span className="font-mono" title={s['statistics-path']}>{basename(s['statistics-path'])}</span> }, { key: 'sn', header: 'Snapshot', cell: (s) => <span className="font-mono">{s['snapshot-id']}</span> },
              { key: 'z', header: 'Size', align: 'right', cell: (s) => formatBytes(s['file-size-in-bytes']) }, { key: 'b', header: 'Blobs', cell: (s) => s['blob-metadata'].map((b) => `${b.type} [fields ${b.fields.join(',')}]`).join('; ') },
              { key: 'a', header: '', cell: (s) => <Button size="xs" variant="outline" onClick={() => setPuffin(s['statistics-path'])}><Microscope className="h-3 w-3" /> Inspect</Button> },
            ]} />
            {d.partition_statistics.length > 0 && <p className="text-xs text-muted-foreground">{d.partition_statistics.length} partition statistics file(s) registered.</p>}
          </div>
        )}</QueryBoundary></Section></TabsContent>
      </Tabs>
      <FileInspectorDrawer tableRef={ref} file={puffin ? { path: puffin, file_type: 'statistics' } : null} initial="puffin" onClose={() => setPuffin(null)} />
      {t && <p className="text-[11px] text-muted-foreground">Current schema {t.current_schema_id} · default spec {t.current_spec_id} · default sort order {t.default_sort_order_id}</p>}
    </div>
  )
}
