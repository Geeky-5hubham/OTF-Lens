import * as React from 'react'
import { useMutation } from '@tanstack/react-query'
import { deltaApi } from '@/api'
import type { DeltaDeleteImpact } from '@/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Field, Input } from '@/components/ui/input'
import { Checkbox, Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Section, SimulationBanner, StatCard } from '@/components/common/blocks'
import { ErrorPanel } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { toastApiError } from '@/lib/errors'
import { formatBytes, formatNumber, formatPercent, formatTs } from '@/lib/utils'
import { Bar, buildDeltaPredicates, hours, leafColumns, PredicateEditor, shortFile, useDeltaSummary } from './shared'
import type { PredRow } from './shared'

function usePredicateState(tableRef: string) {
  const summary = useDeltaSummary(tableRef)
  const schema = summary.data?.table.schemas[summary.data.table.schemas.length - 1]
  const columns = React.useMemo(() => (schema ? leafColumns(schema.fields as never) : []), [schema])
  const [rows, setRows] = React.useState<PredRow[]>([{ column: '', op: 'eq', value: '' }])
  React.useEffect(() => { if (columns.length) setRows((r) => r.map((x) => (x.column ? x : { ...x, column: columns[0] ?? '' }))) }, [columns])
  return { columns, rows, setRows }
}

function ScanPlanner({ tableRef, version }: { tableRef: string; version: string | null }) {
  const { columns, rows, setRows } = usePredicateState(tableRef)
  const m = useMutation({ mutationFn: () => deltaApi.scan(tableRef, buildDeltaPredicates(rows), version ?? undefined), onError: (e) => toastApiError(e, 'Scan planning failed') })
  const p = m.data
  return (
    <div className="space-y-4">
      <Section title="Filters" description="Combined with AND. Uses partition values and per-file min/max statistics; files without statistics are always kept.">
        <PredicateEditor columns={columns} rows={rows} onChange={setRows} idPrefix="Scan" />
        <Button className="mt-3" onClick={() => m.mutate()} loading={m.isPending}>Plan scan</Button>
      </Section>
      {m.isError && <ErrorPanel error={m.error} />}
      {p && (
        <div className="space-y-4" data-testid="delta-scan-result">
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Estimated bytes scanned" value={formatBytes(p.estimated_bytes_scanned)} />
            <StatCard label="Estimated bytes saved" value={formatBytes(p.estimated_bytes_saved)} tone="success" />
            <StatCard label="Pruning ratio" value={formatPercent(p.pruning_ratio)} />
            <StatCard label="Files without statistics" value={formatNumber(p.files_without_statistics)} tone={p.files_without_statistics > 0 ? 'warning' : 'default'} hint="always scanned" />
          </div>
          <Section title="Pruning funnel" description={`${formatNumber(p.total_records)} rows in ${formatNumber(p.total_candidate_files)} files`}>
            <div className="space-y-2.5">
              <Bar label="All active files" files={p.total_candidate_files} bytes={p.total_bytes} total={p.total_candidate_files} />
              <Bar label="After partition pruning" files={p.total_candidate_files - p.skipped_by_partition.files} bytes={p.total_bytes - p.skipped_by_partition.bytes} total={p.total_candidate_files} />
              <Bar label="After statistics pruning (to scan)" files={p.remaining.files} bytes={p.remaining.bytes} total={p.total_candidate_files} />
            </div>
            {p.remaining_files_with_deletion_vectors > 0 && <p className="mt-2 text-xs text-muted-foreground">{p.remaining_files_with_deletion_vectors} of the remaining files carry deletion vectors ({formatNumber(p.remaining_deleted_rows)} rows are filtered at read time).</p>}
          </Section>
          <Section title="Sample of skipped files">
            <SimpleTable caption="Skipped file samples" dense rows={p.skipped_samples} rowKey={(s, i) => `${s.path}-${i}`} empty="No files were skipped."
              columns={[{ key: 'p', header: 'File', cell: (s) => <span className="font-mono" title={s.path}>{shortFile(s.path)}</span> }, { key: 's', header: 'Stage', cell: (s) => <Badge variant="outline">{s.stage}</Badge> }, { key: 'r', header: 'Reason', cell: (s) => s.reason ?? '' }]} />
          </Section>
          <p role="note" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs"><b>Estimate.</b> {p.disclaimer}</p>
        </div>
      )}
    </div>
  )
}

const MIB = 1024 * 1024

function CompactionPlanner({ tableRef, version }: { tableRef: string; version: string | null }) {
  const summary = useDeltaSummary(tableRef)
  const [target, setTarget] = React.useState('')
  const [minInput, setMinInput] = React.useState('2')
  const [dvRatio, setDvRatio] = React.useState('5')
  const m = useMutation({
    mutationFn: () => deltaApi.compaction(tableRef, {
      version: version ?? undefined, target_bytes: target ? Math.round(Number(target) * MIB) : undefined, min_input_files: Number(minInput) || 2, dv_rewrite_ratio: Math.max(0, Math.min(100, Number(dvRatio) || 0)) / 100,
    }),
    onError: (e) => toastApiError(e, 'OPTIMIZE planning failed'),
  })
  const p = m.data
  return (
    <div className="space-y-4">
      <Section title="OPTIMIZE what-if" description="Packs files smaller than the target into larger ones, per partition, the way OPTIMIZE does. Nothing is rewritten.">
        <div className="flex flex-wrap items-end gap-3">
          <Field label={`Target size (MiB), default ${summary.data ? Math.round(summary.data.retention.target_file_bytes / MIB) : 1024}`} htmlFor="opt-target"><Input id="opt-target" type="number" min={1} className="w-40" value={target} onChange={(e) => setTarget(e.target.value)} placeholder="table default" /></Field>
          <Field label="Minimum files per bin" htmlFor="opt-min"><Input id="opt-min" type="number" min={2} className="w-32" value={minInput} onChange={(e) => setMinInput(e.target.value)} /></Field>
          <Field label="Rewrite a lone file above (% deleted)" htmlFor="opt-dv"><Input id="opt-dv" type="number" min={0} max={100} className="w-40" value={dvRatio} onChange={(e) => setDvRatio(e.target.value)} /></Field>
          <Button onClick={() => m.mutate()} loading={m.isPending}>Simulate OPTIMIZE</Button>
        </div>
      </Section>
      {m.isError && <ErrorPanel error={m.error} />}
      {p && (
        <div className="space-y-4" data-testid="delta-compaction-result">
          {p.already_compact && <p role="status" className="rounded-md border border-success/40 bg-success/10 px-3 py-2 text-sm">Nothing to compact with these settings.</p>}
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Files" value={`${formatNumber(p.files_before)} → ${formatNumber(p.files_after)}`} tone={p.files_after < p.files_before ? 'success' : 'default'} />
            <StatCard label="Files rewritten" value={formatNumber(p.files_rewritten)} hint={`into ${formatNumber(p.files_written)} new files`} />
            <StatCard label="Data rewritten" value={formatBytes(p.bytes_rewritten)} hint={`${formatPercent(p.rewrite_fraction)} of the table`} />
            <StatCard label="Partitions affected" value={`${formatNumber(p.partitions_affected)} of ${formatNumber(p.partitions_total)}`} />
          </div>
          <Section title="Partitions with the most work">
            <SimpleTable caption="Compaction by partition" dense rows={p.partitions} rowKey={(r) => r.partition} empty="No partition needs compaction."
              columns={[{ key: 'p', header: 'Partition', cell: (r) => <span className="font-mono">{r.partition}</span> }, { key: 'b', header: 'Files before', align: 'right', cell: (r) => r.files_before },
                { key: 'r', header: 'Rewritten', align: 'right', cell: (r) => r.files_rewritten }, { key: 'w', header: 'New files', align: 'right', cell: (r) => r.files_written },
                { key: 'a', header: 'Files after', align: 'right', cell: (r) => r.files_after }, { key: 'y', header: 'Data rewritten', align: 'right', cell: (r) => formatBytes(r.bytes_rewritten) }]} />
          </Section>
          <ul className="list-disc pl-5 text-xs text-muted-foreground">{p.notes.map((n) => <li key={n}>{n}</li>)}<li>Lone files are skipped ({p.single_file_bins_skipped} here) unless more than {formatPercent(p.deletion_vector_rewrite_ratio, 0)} of their rows are deleted.</li></ul>
          <p role="note" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs"><b>Estimate.</b> {p.disclaimer}</p>
        </div>
      )}
    </div>
  )
}

function VacuumPlanner({ tableRef }: { tableRef: string }) {
  const summary = useDeltaSummary(tableRef)
  const [retention, setRetention] = React.useState('')
  const [useListing, setUseListing] = React.useState(true)
  const m = useMutation({
    mutationFn: () => deltaApi.vacuum(tableRef, { retention_hours: retention === '' ? undefined : Number(retention), use_listing: useListing }),
    onError: (e) => toastApiError(e, 'VACUUM planning failed'),
  })
  const p = m.data
  return (
    <div className="space-y-4">
      <Section title="VACUUM what-if" description="Shows which files VACUUM would delete and which versions would stop being readable. Nothing is deleted.">
        <div className="flex flex-wrap items-end gap-3">
          <Field label={`Retention (hours), default ${hours(summary.data?.retention.deleted_file_retention_hours ?? 168)}`} htmlFor="vac-ret"><Input id="vac-ret" type="number" min={0} className="w-44" value={retention} onChange={(e) => setRetention(e.target.value)} placeholder="table default" /></Field>
          <label className="flex items-center gap-2 pb-2 text-sm"><Checkbox checked={useListing} onCheckedChange={(v) => setUseListing(v === true)} aria-label="List object storage" /> List object storage (accurate, slower)</label>
          <Button onClick={() => m.mutate()} loading={m.isPending}>Simulate VACUUM</Button>
        </div>
      </Section>
      {m.isError && <ErrorPanel error={m.error} />}
      {p && (
        <div className="space-y-4" data-testid="delta-vacuum-result">
          {p.warnings.map((w) => <p key={w} role="status" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs">{w}</p>)}
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Files VACUUM would delete" value={formatNumber(p.deletable_files)} hint={`${formatBytes(p.deletable_bytes)} · ${p.mode === 'listing' ? 'from object listing' : 'estimated from the log'}`} tone={p.deletable_files > 0 ? 'warning' : 'default'} />
            <StatCard label="Retention" value={hours(p.retention_hours)} hint={`cutoff ${formatTs(p.cutoff_ms)}`} />
            <StatCard label="Removed files past retention" value={formatNumber(p.removed_files_past_retention)} hint={`${formatNumber(p.removed_files_within_retention)} still within retention`} />
            <StatCard label="Versions that stop being readable" value={formatNumber(p.time_travel_impact.versions_that_become_unreadable)} tone={p.time_travel_impact.versions_that_become_unreadable > 0 ? 'warning' : 'success'}
              hint={p.time_travel_impact.versions_that_become_unreadable > 0 ? `earliest fully readable: v${p.time_travel_impact.earliest_fully_readable_version}` : 'time travel is unaffected'} />
          </div>
          {!p.time_travel_impact.current_version_readable && <p role="alert" className="text-sm text-destructive">The current version would be affected — do not run this.</p>}
          {p.next_files_become_deletable_ms && <p className="text-xs text-muted-foreground">More removed files become deletable from {formatTs(p.next_files_become_deletable_ms)}.</p>}
          <Section title="Largest files it would delete">
            <SimpleTable caption="VACUUM candidates" dense rows={p.samples} rowKey={(s) => s.path} empty="Nothing would be deleted."
              columns={[{ key: 'p', header: 'Path', cell: (s) => <span className="break-all font-mono">{s.path}</span> }, { key: 's', header: 'Size', align: 'right', cell: (s) => formatBytes(s.size_bytes) },
                { key: 'r', header: 'Why', cell: (s) => <Badge variant={s.reason === 'removed from table' ? 'outline' : 'warning'}>{s.reason}</Badge> }, { key: 'm', header: 'Modified', cell: (s) => formatTs(s.mtime_ms) }]} />
          </Section>
          <p role="note" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs">{p.disclaimer}</p>
        </div>
      )}
    </div>
  )
}

function ImpactBlock({ r }: { r: DeltaDeleteImpact }) {
  return (
    <div className="space-y-4" data-testid="delta-delete-result">
      <div className="grid gap-3 md:grid-cols-4">
        <StatCard label="Files removed outright" value={formatNumber(r.files_dropped.files)} hint={`${formatNumber(r.files_dropped.rows)} rows, no rewrite`} />
        <StatCard label="Files possibly affected" value={formatNumber(r.files_possibly_affected.files)} hint={`${formatNumber(r.files_possibly_affected.rows)} rows scanned`} tone={r.files_possibly_affected.files > 0 ? 'warning' : 'default'} />
        <StatCard label="Rows deleted" value={`${formatNumber(r.rows_deleted_lower_bound)} – ${formatNumber(r.rows_deleted_upper_bound)}`} hint="lower and upper bound" />
        <StatCard label="Data to rewrite" value={formatBytes(r.bytes_to_rewrite)} hint={r.mode === 'deletion_vectors' ? 'deletion vectors are used' : 'copy-on-write'} tone={r.bytes_to_rewrite > 0 ? 'warning' : 'success'} />
      </div>
      <p className="text-sm">{r.explanation}</p>
      <p className="text-xs text-muted-foreground">{formatNumber(r.files_untouched)} of {formatNumber(r.total_files)} files are proven not to match.{r.files_with_unknown_row_counts > 0 ? ` ${r.files_with_unknown_row_counts} files have no row count, so row bounds are incomplete.` : ''}</p>
      <div className="grid gap-4 xl:grid-cols-2">
        <Section title="Removed outright">
          <SimpleTable caption="Dropped files" dense rows={r.dropped_samples} rowKey={(f) => f.path} empty="None." columns={[{ key: 'p', header: 'File', cell: (f) => <span className="font-mono" title={f.path}>{shortFile(f.path)}</span> }, { key: 'r', header: 'Rows', align: 'right', cell: (f) => f.records ?? '—' }]} />
        </Section>
        <Section title="Possibly affected">
          <SimpleTable caption="Possibly affected files" dense rows={r.possibly_affected_samples} rowKey={(f) => f.path} empty="None."
            columns={[{ key: 'p', header: 'File', cell: (f) => <span className="font-mono" title={f.path}>{shortFile(f.path)}</span> }, { key: 'r', header: 'Rows', align: 'right', cell: (f) => f.records ?? '—' }, { key: 'd', header: '', cell: (f) => (f.has_deletion_vector ? <Badge variant="warning">has vector</Badge> : '') }]} />
        </Section>
      </div>
      <p role="note" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs"><b>Estimate.</b> {r.disclaimer}</p>
    </div>
  )
}

function DeleteImpactPlanner({ tableRef, version }: { tableRef: string; version: string | null }) {
  const { columns, rows, setRows } = usePredicateState(tableRef)
  const m = useMutation({ mutationFn: () => deltaApi.deleteImpact(tableRef, buildDeltaPredicates(rows), version ?? undefined), onError: (e) => toastApiError(e, 'Delete impact failed') })
  return (
    <div className="space-y-4">
      <Section title="DELETE what-if" description="Describe the WHERE clause of a DELETE. Leave no predicate to simulate deleting every row.">
        <PredicateEditor columns={columns} rows={rows} onChange={setRows} idPrefix="Delete" />
        <Button className="mt-3" onClick={() => m.mutate()} loading={m.isPending}>Analyze impact</Button>
      </Section>
      {m.isError && <ErrorPanel error={m.error} />}
      {m.data && <ImpactBlock r={m.data} />}
    </div>
  )
}

export function PlannerTab({ tableRef, version }: { tableRef: string; version: string | null }) {
  return (
    <div className="space-y-3">
      <SimulationBanner>These planners only read the transaction log (and, for VACUUM, an object listing). They never rewrite, compact or delete anything.</SimulationBanner>
      <Tabs defaultValue="scan">
        <TabsList aria-label="Planner">
          <TabsTrigger value="scan">Scan</TabsTrigger><TabsTrigger value="optimize">OPTIMIZE</TabsTrigger><TabsTrigger value="vacuum">VACUUM</TabsTrigger><TabsTrigger value="delete">DELETE impact</TabsTrigger>
        </TabsList>
        <TabsContent value="scan"><ScanPlanner tableRef={tableRef} version={version} /></TabsContent>
        <TabsContent value="optimize"><CompactionPlanner tableRef={tableRef} version={version} /></TabsContent>
        <TabsContent value="vacuum"><VacuumPlanner tableRef={tableRef} /></TabsContent>
        <TabsContent value="delete"><DeleteImpactPlanner tableRef={tableRef} version={version} /></TabsContent>
      </Tabs>
    </div>
  )
}
