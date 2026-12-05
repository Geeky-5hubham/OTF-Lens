import * as React from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Play } from 'lucide-react'
import { deltaApi } from '@/api'
import type { DeltaAnalytics, DeltaFile } from '@/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Field, Input, Select } from '@/components/ui/input'
import { CopyButton, Section, StatCard } from '@/components/common/blocks'
import { EmptyState, QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { ChartCard, useChartTheme } from '@/components/charts/Chart'
import { toastApiError } from '@/lib/errors'
import { formatBytes, formatNumber, formatTs } from '@/lib/utils'
import { ChangeTable } from './OverviewSchemaTabs'
import { shortFile, VersionSelect } from './shared'

// ---------------------------------------------------------------- compare
function FileDiff({ title, files, total, tone }: { title: string; files: DeltaFile[]; total: number; tone: 'success' | 'outline' }) {
  return (
    <Section title={`${title} (${formatNumber(total)})`} description={total > files.length ? `Showing the first ${files.length}.` : undefined}>
      <SimpleTable caption={title} dense rows={files} rowKey={(f) => f.path} empty="None."
        columns={[{ key: 'p', header: 'File', cell: (f) => <span className="font-mono" title={f.path}>{shortFile(f.path)}</span> }, { key: 's', header: 'Size', align: 'right', cell: (f) => formatBytes(f.size_bytes) },
          { key: 'r', header: 'Rows', align: 'right', cell: (f) => (f.logical_records == null ? '—' : formatNumber(f.logical_records)) }, { key: 'k', header: '', cell: () => <Badge variant={tone}>{title.toLowerCase().includes('added') ? 'added' : 'removed'}</Badge> }]} />
    </Section>
  )
}

const signed = (n: number | null) => (n == null ? '—' : `${n > 0 ? '+' : ''}${formatNumber(n)}`)

export function CompareTab({ tableRef, version }: { tableRef: string; version: string | null }) {
  const versions = useQuery({ queryKey: ['table', tableRef, 'delta', 'versions', 'options'], queryFn: () => deltaApi.versions(tableRef, 0, 200) })
  const items = React.useMemo(() => versions.data?.items ?? [], [versions.data])
  const [from, setFrom] = React.useState('')
  const [to, setTo] = React.useState('')
  React.useEffect(() => {
    if (items.length === 0 || from || to) return
    const newest = version ?? items[0]?.version_id ?? ''
    const idx = items.findIndex((v) => v.version_id === newest)
    setTo(newest)
    setFrom(items[Math.min(idx + 1, items.length - 1)]?.version_id ?? newest)
  }, [items, version, from, to])
  const m = useMutation({ mutationFn: () => deltaApi.compare(tableRef, from, to), onError: (e) => toastApiError(e, 'Comparison failed') })
  const c = m.data
  return (
    <div className="space-y-4">
      <Section title="Compare two versions" description="Shows what changes in the table when going from the first version to the second: files, deletion vectors, schema, configuration and protocol.">
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-xs font-medium text-muted-foreground">From<VersionSelect tableRef={tableRef} value={from} onChange={setFrom} label="Compare from version" /></label>
          <label className="space-y-1 text-xs font-medium text-muted-foreground">To<VersionSelect tableRef={tableRef} value={to} onChange={setTo} label="Compare to version" /></label>
          <Button onClick={() => m.mutate()} disabled={!from || !to} loading={m.isPending}><Play className="h-4 w-4" /> Compare</Button>
        </div>
      </Section>
      {c && (
        <div className="space-y-4" data-testid="delta-compare-result">
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Files" value={signed(c.totals.delta.files)} hint={`${formatNumber(c.totals.from.files)} → ${formatNumber(c.totals.to.files)}`} />
            <StatCard label="Size" value={c.totals.delta.bytes == null ? '—' : `${c.totals.delta.bytes > 0 ? '+' : ''}${formatBytes(c.totals.delta.bytes)}`} hint={`${formatBytes(c.totals.from.bytes)} → ${formatBytes(c.totals.to.bytes)}`} />
            <StatCard label="Rows" value={signed(c.totals.delta.records)} hint={c.totals.from.records == null || c.totals.to.records == null ? 'row counts incomplete' : `${formatNumber(c.totals.from.records)} → ${formatNumber(c.totals.to.records)}`} />
            <StatCard label="Rows hidden by vectors" value={signed(c.totals.delta.deleted_rows)} hint={`${c.totals.from.deleted_rows} → ${c.totals.to.deleted_rows}`} tone={(c.totals.delta.deleted_rows ?? 0) > 0 ? 'warning' : 'default'} />
          </div>
          <p className="text-xs text-muted-foreground">{c.versions_between} commit(s) between {c.from_version} and {c.to_version}: {Object.entries(c.operations_between).map(([o, n]) => `${n} ${o}`).join(', ') || 'none'}.</p>
          <div className="grid gap-4 xl:grid-cols-2">
            <FileDiff title="Files added" files={c.added_files} total={c.added_total} tone="success" />
            <FileDiff title="Files removed" files={c.removed_files} total={c.removed_total} tone="outline" />
          </div>
          {c.deletion_vector_changes_total > 0 && (
            <Section title={`Deletion vector changes (${c.deletion_vector_changes_total})`} description="Files present in both versions whose deletion vector differs.">
              <SimpleTable caption="Deletion vector changes" dense rows={c.deletion_vector_changes} rowKey={(x) => x.path}
                columns={[{ key: 'p', header: 'File', cell: (x) => <span className="font-mono" title={x.path}>{shortFile(x.path)}</span> }, { key: 'b', header: 'Deleted before', align: 'right', cell: (x) => formatNumber(x.deleted_rows_before) },
                  { key: 'a', header: 'Deleted after', align: 'right', cell: (x) => formatNumber(x.deleted_rows_after) }]} />
            </Section>
          )}
          {c.schema_changes.length > 0 && <Section title="Schema changes"><ChangeTable changes={c.schema_changes} /></Section>}
          {c.partition_columns.changed && <p className="text-sm"><Badge variant="warning">partitioning changed</Badge> {c.partition_columns.from.join(', ') || 'none'} → {c.partition_columns.to.join(', ') || 'none'}</p>}
          {Object.keys(c.configuration_changes).length > 0 && (
            <Section title="Configuration changes">
              <SimpleTable caption="Configuration changes" dense rows={Object.entries(c.configuration_changes)} rowKey={([k]) => k}
                columns={[{ key: 'k', header: 'Property', cell: ([k]) => <span className="font-mono">{k}</span> }, { key: 'o', header: 'Before', cell: ([, x]) => x.old ?? '—' }, { key: 'n', header: 'After', cell: ([, x]) => x.new ?? '—' }]} />
            </Section>
          )}
          {c.protocol_changed && <p className="text-sm"><Badge variant="warning">protocol changed</Badge> {JSON.stringify(c.protocol.from)} → {JSON.stringify(c.protocol.to)}</p>}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- analytics
function useAxis() {
  const t = useChartTheme()
  const axis = React.useMemo(() => ({ axisLabel: { color: t.muted }, axisLine: { lineStyle: { color: t.border } }, splitLine: { lineStyle: { color: t.border, opacity: 0.4 } } }), [t])
  return { t, axis }
}

const GRID = { left: 56, right: 16, top: 24, bottom: 48 }

function Charts({ a }: { a: DeltaAnalytics }) {
  const { axis } = useAxis()
  const histogram = React.useMemo(() => ({ tooltip: { trigger: 'axis' }, grid: GRID, xAxis: { type: 'category', data: a.files.histogram.map((b) => b.label), ...axis }, yAxis: { type: 'value', name: 'files', ...axis }, series: [{ type: 'bar', data: a.files.histogram.map((b) => b.files) }] }), [a, axis])
  const partitions = React.useMemo(() => ({ tooltip: { trigger: 'axis' }, grid: { ...GRID, left: 140 }, yAxis: { type: 'category', data: a.partitions.top_by_files.slice(0, 15).map((p) => p.partition).reverse(), ...axis }, xAxis: { type: 'value', name: 'files', ...axis }, series: [{ type: 'bar', data: a.partitions.top_by_files.slice(0, 15).map((p) => p.files).reverse() }] }), [a, axis])
  const growth = React.useMemo(() => ({
    tooltip: { trigger: 'axis' }, legend: { top: 0 }, grid: { ...GRID, right: 56 }, xAxis: { type: 'category', data: a.growth.map((g) => `v${g.version}`), ...axis },
    yAxis: [{ type: 'value', name: 'files', ...axis }, { type: 'value', name: 'rows', ...axis, splitLine: { show: false } }],
    series: [{ name: 'Files', type: 'line', data: a.growth.map((g) => g.files) }, { name: 'Rows', type: 'line', yAxisIndex: 1, data: a.growth.map((g) => g.records) }],
  }), [a, axis])
  const commits = React.useMemo(() => ({ tooltip: { trigger: 'axis' }, grid: GRID, xAxis: { type: 'category', data: a.commits.per_day.map((d) => d.day), ...axis }, yAxis: { type: 'value', name: 'commits', ...axis }, series: [{ type: 'bar', data: a.commits.per_day.map((d) => d.commits) }] }), [a, axis])
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <ChartCard title="File size distribution" description={`Target file size ${formatBytes(a.files.target_file_bytes)}`} option={histogram} height={260}
        summary={`${formatNumber(a.files.count)} files, median ${formatBytes(a.files.median)}, 10th–90th percentile ${formatBytes(a.files.p10)}–${formatBytes(a.files.p90)}.`}
        table={{ headers: ['Size range', 'Files', 'Bytes'], rows: a.files.histogram.map((b) => [b.label, b.files, b.bytes]) }} empty={a.files.count === 0} />
      <ChartCard title="Largest partitions" description="By number of files" option={partitions} height={260}
        summary={`${formatNumber(a.partitions.count)} partitions; the largest holds ${formatNumber(a.partitions.max_files)} files${a.partitions.skew_ratio ? ` (${a.partitions.skew_ratio.toFixed(1)}× the median)` : ''}.`}
        table={{ headers: ['Partition', 'Files', 'Bytes', 'Rows'], rows: a.partitions.top_by_files.map((p) => [p.partition, p.files, p.bytes, p.records]) }} empty={a.partitions.count === 0} />
      <ChartCard title="Growth by version" description="Active files and rows after each commit" option={growth} height={260}
        summary={`${a.growth.length} versions loaded.`} table={{ headers: ['Version', 'Files', 'Bytes', 'Rows'], rows: a.growth.map((g) => [g.version, g.files, g.bytes, g.records]) }} empty={a.growth.length === 0} />
      <ChartCard title="Commit activity" description="Commits per day" option={commits} height={260}
        summary={a.commits.operations.map((o) => `${o.commits} ${o.operation}`).join(', ') || 'No commits.'}
        table={{ headers: ['Day', 'Commits'], rows: a.commits.per_day.map((d) => [d.day, d.commits]) }} empty={a.commits.per_day.length === 0} />
    </div>
  )
}

export function AnalyticsTab({ tableRef, version }: { tableRef: string; version: string | null }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'analytics', version], queryFn: () => deltaApi.analytics(tableRef, version ?? undefined) })
  return (
    <QueryBoundary query={q} rows={6}>
      {(a) => (
        <div className="space-y-4">
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Files" value={formatNumber(a.files.count)} hint={formatBytes(a.files.bytes)} />
            <StatCard label="Median file" value={formatBytes(a.files.median)} hint={`min ${formatBytes(a.files.min)} · max ${formatBytes(a.files.max)}`} />
            <StatCard label="Partitions" value={formatNumber(a.partitions.count)} hint={a.partitions.skew_ratio ? `skew ${a.partitions.skew_ratio.toFixed(1)}× median` : undefined} />
            <StatCard label="Rows hidden by vectors" value={formatNumber(a.deletion_vectors.deleted_rows)} hint={`${a.deletion_vectors.files} files · ${a.deletion_vectors.high_ratio_files} heavily deleted`} tone={a.deletion_vectors.high_ratio_files > 0 ? 'warning' : 'default'} />
          </div>
          <Charts a={a} />
        </div>
      )}
    </QueryBoundary>
  )
}

// ---------------------------------------------------------------- storage
export function StorageTab({ tableRef }: { tableRef: string }) {
  const m = useMutation({ mutationFn: () => deltaApi.storage(tableRef), onError: (e) => toastApiError(e, 'Storage comparison failed') })
  const s = m.data
  return (
    <div className="space-y-4">
      <Section title="Compare the log with object storage" description="Lists every object under the table location and compares it with what the transaction log references. Listing a large table can take a while and costs one request per 1,000 objects.">
        <Button onClick={() => m.mutate()} loading={m.isPending}><Play className="h-4 w-4" /> {s ? 'Run again' : 'Run comparison'}</Button>
      </Section>
      {!s && !m.isPending && <EmptyState title="Not run yet" description="Run the comparison to find missing data files, unreferenced files and removed files that are still in storage." />}
      {s && !s.listed && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm">Could not list the table location: {s.listing_error}</p>}
      {s?.listed && (
        <div className="space-y-4" data-testid="delta-storage-result">
          {s.truncated && <p role="status" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-sm">The listing was cut off at the object limit, so missing and unreferenced files are not reported.</p>}
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Objects listed" value={formatNumber(s.objects_listed)} />
            <StatCard label="Active files found" value={`${formatNumber(s.live_files_found)} of ${formatNumber(s.live_files)}`} tone={(s.missing_total ?? 0) > 0 ? 'danger' : 'success'} />
            <StatCard label="Unreferenced" value={formatNumber(s.unreferenced_total)} hint={formatBytes(s.unreferenced_bytes)} tone={(s.unreferenced_total ?? 0) > 0 ? 'warning' : 'default'} />
            <StatCard label="Removed, still stored" value={formatNumber(s.removed_still_present_total)} hint={formatBytes(s.removed_still_present_bytes)} />
          </div>
          {(s.missing_total ?? 0) > 0 && (
            <Section title={`Missing data files (${s.missing_total})`} description="Active in the log but absent from storage: reads of these files fail.">
              <SimpleTable caption="Missing files" dense rows={s.missing_files ?? []} rowKey={(f) => f.path} columns={[{ key: 'p', header: 'Path', cell: (f) => <span className="font-mono">{f.path}</span> }, { key: 's', header: 'Size', align: 'right', cell: (f) => formatBytes(f.size_bytes) }]} />
            </Section>
          )}
          {(s.missing_dv_total ?? 0) > 0 && (
            <Section title={`Missing deletion vector files (${s.missing_dv_total})`}>
              <SimpleTable caption="Missing deletion vectors" dense rows={s.missing_deletion_vectors ?? []} rowKey={(f) => f.path} columns={[{ key: 'p', header: 'Data file', cell: (f) => <span className="font-mono">{f.path}</span> }, { key: 'l', header: 'Expected location', cell: (f) => <span className="break-all font-mono">{f.location}</span> }]} />
            </Section>
          )}
          <Section title={`Unreferenced files (${formatNumber(s.unreferenced_total)})`} description={`No loaded version references these, and they are older than ${s.grace_hours} hours${(s.recent_unreferenced_skipped ?? 0) > 0 ? ` (${s.recent_unreferenced_skipped} newer ones are ignored: they may be writes in progress)` : ''}.`}>
            <SimpleTable caption="Unreferenced files" dense rows={s.unreferenced ?? []} rowKey={(f) => f.path} empty="No unreferenced files."
              columns={[{ key: 'p', header: 'Path', cell: (f) => <span className="break-all font-mono">{f.path}</span> }, { key: 's', header: 'Size', align: 'right', cell: (f) => formatBytes(f.size_bytes) }, { key: 't', header: 'Modified', cell: (f) => formatTs(f.mtime_ms) }]} />
          </Section>
          <Section title={`Removed from the table but still stored (${formatNumber(s.removed_still_present_total)})`} description="Time travel and long-running readers may still need these. VACUUM deletes them once past retention.">
            <SimpleTable caption="Removed files still stored" dense rows={s.removed_still_present ?? []} rowKey={(f) => f.path} empty="None."
              columns={[{ key: 'p', header: 'Path', cell: (f) => <span className="break-all font-mono">{f.path}</span> }, { key: 's', header: 'Size', align: 'right', cell: (f) => formatBytes(f.size_bytes) }, { key: 't', header: 'Removed', cell: (f) => formatTs(f.deletion_timestamp_ms) }]} />
          </Section>
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- SQL
export function SqlTab({ tableRef, version }: { tableRef: string; version: string | null }) {
  const [engine, setEngine] = React.useState('spark')
  const [datalake, setDatalake] = React.useState('')
  const [appliedDatalake, setAppliedDatalake] = React.useState('')
  const lake = engine === 'teradata' ? appliedDatalake || undefined : undefined
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'sql', engine, version, lake], queryFn: () => deltaApi.sql(tableRef, engine, version ?? undefined, lake) })
  return (
    <Section title="SQL templates" description="Ready-to-adapt statements for this table. OTF Lens only generates them; it never runs SQL against your table."
      actions={<Select aria-label="SQL engine" className="h-8 w-40 text-xs" value={engine} onChange={(e) => setEngine(e.target.value)}><option value="spark">Apache Spark</option><option value="trino">Trino</option><option value="teradata">Teradata</option></Select>}>
      {engine === 'teradata' && (
        <form className="mb-4 flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); setAppliedDatalake(datalake.trim()) }}>
          <Field label="Teradata DATALAKE name" htmlFor="delta-sql-datalake">
            <Input id="delta-sql-datalake" value={datalake} onChange={(e) => setDatalake(e.target.value)} maxLength={128} placeholder="e.g. ss255379_datalake_delta" />
          </Field>
          <Button type="submit" size="sm">Generate SQL</Button>
          <p className="w-full text-xs text-muted-foreground">Enter the DATALAKE object name, not the Glue connection name. Leave blank to use a placeholder.</p>
        </form>
      )}
      {engine === 'teradata' && datalake.trim() !== appliedDatalake ? (
        <p className="text-sm text-muted-foreground">Select Generate SQL to apply the DATALAKE name.</p>
      ) : <QueryBoundary query={q} rows={4}>
        {(r) => (
          <div className="space-y-3">
            <p role="note" className="text-xs text-muted-foreground">{r.disclaimer}</p>
            {r.templates.map((t) => (
              <div key={t.id} className="rounded-md border p-3" data-testid="delta-sql-template">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-medium">{t.title}</h3>
                  {t.destructive && <Badge variant="destructive">changes the table</Badge>}
                  <CopyButton text={t.sql} label="Copy SQL" className="ml-auto" />
                </div>
                <pre className="mt-2 overflow-auto rounded bg-muted p-2 font-mono text-xs">{t.sql}</pre>
                {t.notes && <p className="mt-1 text-xs text-muted-foreground">{t.notes}</p>}
              </div>
            ))}
          </div>
        )}
      </QueryBoundary>}
    </Section>
  )
}
