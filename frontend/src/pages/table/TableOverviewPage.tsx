import { Link } from 'react-router-dom'
import { Boxes, Database, FileStack, GitBranch, HardDrive, Layers, ListTree, Rows3, Trash2 } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Section, StatCard, KeyValue, CopyButton } from '@/components/common/blocks'
import { QueryBoundary } from '@/components/common/feedback'
import { OperationBadge } from '@/components/common/badges'
import { useCapabilities, useTableOverview, useTableRef } from '@/hooks/useTable'
import { formatBytes, formatNumber, formatTs } from '@/lib/utils'
import { useSelectedSnapshot } from '@/stores'

const USES: [keyof import('@/api/types').TableCapabilities, string][] = [
  ['uses_position_deletes', 'Position deletes'], ['uses_equality_deletes', 'Equality deletes'], ['uses_deletion_vectors', 'Deletion vectors'],
  ['uses_row_lineage', 'Row lineage'], ['uses_nested_types', 'Nested types'], ['uses_variant_type', 'Variant type'], ['uses_geo_types', 'Geo types'],
  ['uses_default_values', 'Default values'], ['uses_unknown_type', 'Unknown type'], ['uses_timestamp_nanos', 'Timestamp (ns)'],
  ['has_partition_evolution', 'Partition evolution'], ['has_schema_evolution', 'Schema evolution'], ['has_branches_or_tags', 'Branches / tags'],
  ['has_statistics_files', 'Statistics files'], ['has_encryption', 'Encryption'],
]

export default function TableOverviewPage() {
  const ref = useTableRef()
  const q = useTableOverview(ref)
  const caps = useCapabilities()
  const [selected] = useSelectedSnapshot(ref)
  const base = `/t/${encodeURIComponent(ref)}`
  return (
    <div className="space-y-4 p-4">
      <QueryBoundary query={q} rows={6}>
        {(o) => {
          const t = o.table
          const c = o.counters
          const fmt = caps.data?.formats.find((f) => f.format === t.format)
          return (
            <>
              <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
                <StatCard label="Snapshots" value={formatNumber(c.snapshots)} icon={<GitBranch className="h-4 w-4" />} hint={`${c.refs} refs`} />
                <StatCard label="Schemas" value={formatNumber(c.schemas)} icon={<Layers className="h-4 w-4" />} hint={`${c.partition_specs} specs · ${c.sort_orders} sort orders`} />
                <StatCard label="Manifests" value={formatNumber(c.manifests)} icon={<ListTree className="h-4 w-4" />} hint={`${c.data_manifests} data · ${c.delete_manifests} delete`} />
                <StatCard label="Data files" value={formatNumber(c.data_files)} icon={<FileStack className="h-4 w-4" />} />
                <StatCard label="Delete files" value={formatNumber(c.delete_files)} icon={<Trash2 className="h-4 w-4" />} tone={c.delete_files > 0 ? 'warning' : 'default'} />
                <StatCard label="Size" value={formatBytes(c.total_bytes)} icon={<HardDrive className="h-4 w-4" />} hint={`${formatNumber(c.total_records)} records`} />
              </div>
              <p className="text-[11px] text-muted-foreground">Counters source: {c.source}.</p>
              <div className="grid gap-4 lg:grid-cols-2">
                <Section title="Table" actions={<Badge variant="info"><Database className="h-3 w-3" />{t.format} v{t.format_version}</Badge>}>
                  <KeyValue mono items={[
                    { label: 'Identifier', value: t.ident },
                    { label: 'Format', value: `${t.format}${fmt ? ` (${fmt.status})` : ''}` },
                    { label: 'Format version', value: t.format_version },
                    { label: 'UUID', value: t.table_uuid, copy: t.table_uuid ?? undefined },
                    { label: 'Location', value: t.location, copy: t.location },
                    { label: 'Metadata file', value: t.metadata_location },
                    { label: 'Last updated', value: formatTs(t.last_updated_ms) },
                    { label: 'Current schema id', value: t.current_schema_id },
                    { label: 'Default spec id', value: t.current_spec_id },
                    { label: 'Default sort order id', value: t.default_sort_order_id },
                  ]} />
                </Section>
                <Section title="Current snapshot" actions={<Link className="text-xs text-primary hover:underline" to={`${base}/snapshots`}>All snapshots →</Link>}>
                  {o.current_snapshot ? (
                    <KeyValue mono items={[
                      { label: 'Snapshot id', value: <Link className="text-primary hover:underline" to={`${base}/snapshots/${o.current_snapshot.id}`}>{o.current_snapshot.id}</Link>, copy: o.current_snapshot.id },
                      { label: 'Operation', value: <OperationBadge op={o.current_snapshot.operation} /> },
                      { label: 'Committed', value: formatTs(o.current_snapshot.timestamp_ms) },
                      { label: 'Manifest list', value: o.current_snapshot.manifest_list },
                      { label: 'Selected in UI', value: selected ?? 'current (default)' },
                    ]} />
                  ) : <p className="text-sm text-muted-foreground">This table has no snapshots yet.</p>}
                  <div className="mt-3 flex flex-wrap gap-2">
                    {t.refs.map((r) => <Badge key={r.name} variant={r.kind === 'tag' ? 'info' : 'default'}>{r.kind}: {r.name} → {r.version_id}</Badge>)}
                  </div>
                </Section>
              </div>
              <Section title="Capabilities" description="What this table uses and what the format plugin can show. Sidebar sections follow these flags.">
                <div className="space-y-3">
                  <div>
                    <p className="mb-1 text-xs font-medium text-muted-foreground">Plugin features</p>
                    <div className="flex flex-wrap gap-1.5">{t.capabilities.supports.map((s) => <Badge key={s} variant="success"><Boxes className="h-3 w-3" />{s}</Badge>)}</div>
                  </div>
                  <div>
                    <p className="mb-1 text-xs font-medium text-muted-foreground">Used by this table</p>
                    <div className="flex flex-wrap gap-1.5">
                      {USES.filter(([k]) => t.capabilities[k] === true).map(([k, l]) => <Badge key={k} variant="warning">{l}</Badge>)}
                      {t.capabilities.partition_transforms.map((x) => <Badge key={x} variant="outline">transform: {x}</Badge>)}
                      {USES.every(([k]) => t.capabilities[k] !== true) && <span className="text-xs text-muted-foreground">No advanced features in use.</span>}
                    </div>
                  </div>
                </div>
              </Section>
              <Section title="Properties" description={`${Object.keys(t.properties).length} table properties`}>
                {Object.keys(t.properties).length === 0 ? <p className="text-sm text-muted-foreground">No properties set.</p> : (
                  <table className="w-full text-xs" aria-label="Table properties">
                    <thead><tr className="text-left text-muted-foreground"><th className="py-1 pr-4 font-medium">Key</th><th className="py-1 font-medium">Value</th></tr></thead>
                    <tbody>
                      {Object.entries(t.properties).map(([k, v]) => (
                        <tr key={k} className="border-t"><td className="py-1.5 pr-4 font-mono">{k}</td><td className="break-all py-1.5 font-mono">{v}<CopyButton text={v} className="ml-1 inline-flex align-middle" /></td></tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Section>
              <div className="flex items-center gap-2 text-xs text-muted-foreground"><Rows3 className="h-3.5 w-3.5" /> Loaded {formatTs(t.loaded_at_ms)} · manifest index {o.index_ready ? 'ready' : 'not built yet (built on first Files / Storage use)'}</div>
            </>
          )
        }}
      </QueryBoundary>
    </div>
  )
}
