import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { deltaApi } from '@/api'
import type { DeltaFieldChange, DeltaSchemaField } from '@/api'
import { Badge } from '@/components/ui/badge'
import { KeyValue, Section, StatCard } from '@/components/common/blocks'
import { QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { formatBytes, formatNumber, formatTs } from '@/lib/utils'
import { hours, useDeltaSummary } from './shared'

export function OverviewTab({ tableRef }: { tableRef: string }) {
  const q = useDeltaSummary(tableRef)
  return (
    <QueryBoundary query={q} rows={6}>
      {(s) => {
        const c = s.counters
        const features = [...new Set([...s.protocol.reader_features, ...s.protocol.writer_features])]
        const checkpointInterval = s.configuration['delta.checkpointInterval']
        const intervalValue = checkpointInterval === undefined
          ? 'Not specified; writer default unknown'
          : /^[0-9]+$/.test(checkpointInterval.trim()) && /[1-9]/.test(checkpointInterval)
            ? `${checkpointInterval.trim()} commits (table property)`
            : `Invalid table property: ${checkpointInterval || '(empty)'}`
        return (
          <div className="space-y-4">
            {!s.log.history_complete && (
              <p role="status" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-sm">
                <b>Partial history.</b> {s.log.history_note ?? 'Older versions are not loaded.'} Version {s.counters.first_version} is the earliest you can inspect or compare.
              </p>
            )}
            <div className="grid gap-3 md:grid-cols-4">
              <StatCard label="Current version" value={s.current_version.id} hint={`${s.current_version.operation ?? 'unknown operation'} · ${formatTs(s.current_version.timestamp_ms)}`} />
              <StatCard label="Active data files" value={formatNumber(c.data_files)} hint={`${formatNumber(c.tombstones)} removed files still tracked`} />
              <StatCard label="Size" value={formatBytes(c.total_bytes)} />
              <StatCard label="Rows" value={c.total_records == null ? 'Unknown' : formatNumber(c.total_records)}
                hint={c.records_complete ? 'After applying deletion vectors' : `${formatNumber(c.files_without_row_counts)} files have no row count`} tone={c.records_complete ? 'default' : 'warning'} />
            </div>
            <div className="grid gap-3 md:grid-cols-3">
              <StatCard label="Files with deletion vectors" value={formatNumber(c.deletion_vector_files)} hint={`${formatNumber(c.deleted_rows_in_vectors)} rows hidden`} tone={c.deletion_vector_files > 0 ? 'warning' : 'default'} />
              <StatCard label="Commits loaded" value={formatNumber(c.versions_loaded)} hint={`versions ${c.first_version}–${c.latest_version}`} />
              <StatCard label="Schema revisions" value={formatNumber(c.schema_revisions)} />
            </div>
            <div className="grid gap-4 xl:grid-cols-2">
              <Section title="Protocol and features" description="What a reader or writer must support to use this table.">
                <KeyValue items={[
                  { label: 'Minimum reader version', value: s.protocol.min_reader_version ?? '—' },
                  { label: 'Minimum writer version', value: s.protocol.min_writer_version ?? '—' },
                  { label: 'Column mapping', value: s.column_mapping_mode },
                  { label: 'Partition columns', value: s.partition_columns.length ? s.partition_columns.join(', ') : 'none (unpartitioned)' },
                ]} />
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {features.length === 0 ? <span className="text-xs text-muted-foreground">No table features declared.</span> : features.map((f) => <Badge key={f} variant="info">{f}</Badge>)}
                </div>
              </Section>
              <Section title="Transaction log" description="Readers rebuild the table from the latest checkpoint plus later commits.">
                <KeyValue items={[
                  { label: 'Latest checkpoint', value: s.log.latest_checkpoint ?? 'none' },
                  { label: 'Commits since checkpoint', value: s.log.commits_since_checkpoint ?? `${c.latest_version + 1} (no checkpoint)` },
                  { label: 'Checkpoint interval', value: intervalValue },
                  { label: 'Loaded from', value: s.log.loaded_from_checkpoint != null ? `checkpoint ${s.log.loaded_from_checkpoint}` : 'version 0 (full history)' },
                  { label: 'Recent checkpoints', value: s.log.checkpoint_versions.length ? s.log.checkpoint_versions.join(', ') : '—' },
                ]} />
                <p className="mt-2 text-xs text-muted-foreground">The interval is read from delta.checkpointInterval in table metadata. The writer may use a different default or not honor this property; checkpoint creation is not guaranteed.</p>
              </Section>
              <Section title="Retention and sizing" description="Settings that decide what VACUUM and OPTIMIZE may do.">
                <KeyValue items={[
                  { label: 'Removed-file retention', value: hours(s.retention.deleted_file_retention_hours) },
                  { label: 'Log retention', value: hours(s.retention.log_retention_hours) },
                  { label: 'Target file size', value: formatBytes(s.retention.target_file_bytes) },
                ]} />
              </Section>
              <Section title="Table configuration" description="Properties stored in the table's metadata.">
                {Object.keys(s.configuration).length === 0 ? <p className="text-sm text-muted-foreground">No properties set.</p> : (
                  <SimpleTable caption="Table configuration" dense rows={Object.entries(s.configuration)} rowKey={([k]) => k}
                    columns={[{ key: 'k', header: 'Property', cell: ([k]) => <span className="font-mono">{k}</span> }, { key: 'v', header: 'Value', cell: ([, v]) => <span className="font-mono">{v}</span> }]} />
                )}
              </Section>
            </div>
          </div>
        )
      }}
    </QueryBoundary>
  )
}

function FieldRows({ fields, depth = 0 }: { fields: DeltaSchemaField[]; depth?: number }): React.ReactNode {
  return fields.map((f) => (
    <React.Fragment key={`${depth}-${f.id}-${f.name}`}>
      <tr className="border-t">
        <td className="px-2 py-1" style={{ paddingLeft: 8 + depth * 16 }}><span className="font-mono">{f.name}</span></td>
        <td className="px-2 py-1 font-mono text-muted-foreground">{f.type.length > 60 ? `${f.type.slice(0, 57)}…` : f.type}</td>
        <td className="px-2 py-1">{f.required ? <Badge variant="outline">required</Badge> : <span className="text-muted-foreground">nullable</span>}</td>
        <td className="px-2 py-1 text-muted-foreground">{f.doc ?? ''}</td>
      </tr>
      {f.children.length > 0 && <FieldRows fields={f.children} depth={depth + 1} />}
    </React.Fragment>
  ))
}

const CHANGE_VARIANT: Record<string, 'success' | 'destructive' | 'warning' | 'info'> = { added: 'success', dropped: 'destructive', renamed: 'info', retyped: 'warning', required_changed: 'warning', doc_changed: 'info' }

export function ChangeTable({ changes }: { changes: DeltaFieldChange[] }) {
  return (
    <SimpleTable caption="Schema changes" dense rows={changes} rowKey={(c, i) => `${c.change}-${c.field_id}-${i}`} empty="No schema changes."
      columns={[
        { key: 'v', header: 'Version', cell: (c) => c.version_id ?? '—' },
        { key: 'c', header: 'Change', cell: (c) => <Badge variant={CHANGE_VARIANT[c.change] ?? 'outline'}>{c.change.replace('_', ' ')}</Badge> },
        { key: 'n', header: 'Column', cell: (c) => <span className="font-mono">{c.old_name && c.new_name && c.old_name !== c.new_name ? `${c.old_name} → ${c.new_name}` : (c.new_name ?? c.old_name)}</span> },
        { key: 't', header: 'Type', cell: (c) => <span className="font-mono">{c.old_type && c.new_type ? `${c.old_type} → ${c.new_type}` : (c.new_type ?? c.old_type ?? '')}</span> },
      ]} />
  )
}

export function SchemaTab({ tableRef }: { tableRef: string }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'schema'], queryFn: () => deltaApi.schema(tableRef) })
  return (
    <QueryBoundary query={q} rows={6}>
      {(s) => {
        const current = s.items[s.items.length - 1]
        return (
          <div className="space-y-4">
            {s.note && <p role="note" className="rounded-md border bg-muted/40 px-3 py-2 text-xs">{s.note}</p>}
            <Section title="Current schema" description={current ? `Revision ${current.schema_id}, in effect since version ${current.introduced_in_version}. Partitioned by ${current.partition_columns.join(', ') || 'nothing'}.` : undefined}>
              <div className="overflow-auto rounded-md border">
                <table className="w-full border-collapse text-xs" aria-label="Current schema">
                  <thead className="bg-muted"><tr>{['Column', 'Type', 'Nullability', 'Comment'].map((h) => <th key={h} scope="col" className="px-2 py-1.5 text-left font-semibold text-muted-foreground">{h}</th>)}</tr></thead>
                  <tbody>{current && <FieldRows fields={current.fields} />}</tbody>
                </table>
              </div>
            </Section>
            <Section title="Schema evolution" description={`${s.items.length} revision${s.items.length === 1 ? '' : 's'} found in the loaded log.`}>
              <ChangeTable changes={s.history} />
            </Section>
          </div>
        )
      }}
    </QueryBoundary>
  )
}
