import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { analyticsApi, diagnosticsApi, ApiError } from '@/api'
import type { CommitActivity, FileAnalytics, Growth } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Field, Input, Select } from '@/components/ui/input'
import { PageHeader, Section } from '@/components/common/blocks'
import { ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { ChartCard } from '@/components/charts/Chart'
import { useTableRef } from '@/hooks/useTable'
import { formatBytes, formatNumber, formatTs } from '@/lib/utils'
import { useSelectionStore } from '@/stores'

type Opt = Record<string, unknown>
const axisBase = {}

export function sizeHistogramOption(a: FileAnalytics): Opt {
  return {
    tooltip: { trigger: 'axis' }, legend: { data: ['Files', 'Bytes'] }, grid: { left: 60, right: 60, top: 40, bottom: 40 },
    xAxis: { type: 'category', data: a.size_histogram.map((b) => b.bucket), ...axisBase },
    yAxis: [{ type: 'value', name: 'Files' }, { type: 'value', name: 'Bytes', axisLabel: { formatter: (v: number) => formatBytes(v, 0) } }],
    series: [{ name: 'Files', type: 'bar', data: a.size_histogram.map((b) => b.files) }, { name: 'Bytes', type: 'bar', yAxisIndex: 1, data: a.size_histogram.map((b) => b.bytes) }],
  }
}

export function categoriesOption(a: FileAnalytics): Opt {
  const c = a.size_categories
  return {
    tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' }, legend: { bottom: 0 },
    series: [{ type: 'pie', radius: ['45%', '70%'], data: [{ name: `Small (< ${formatBytes(c.small_threshold_bytes, 0)})`, value: c.small }, { name: 'Target range', value: c.target }, { name: `Oversized (> ${formatBytes(c.oversized_threshold_bytes, 0)})`, value: c.oversized }] }],
  }
}

export function heatmapOption(a: FileAnalytics): Opt {
  const parts = a.partition_heatmap.slice(0, 60)
  const metrics = ['files', 'bytes', 'records'] as const
  const max = Object.fromEntries(metrics.map((m) => [m, Math.max(1, ...parts.map((p) => p[m]))]))
  const data = parts.flatMap((p, y) => metrics.map((m, x) => [x, y, Number((p[m] / max[m]).toFixed(3)), p[m]]))
  return {
    tooltip: { formatter: (p: { data: number[] }) => `${parts[p.data[1]].partition}<br/>${metrics[p.data[0]]}: ${formatNumber(p.data[3])}` },
    grid: { left: 130, right: 40, top: 20, bottom: 60 },
    xAxis: { type: 'category', data: ['Files', 'Bytes', 'Records'], splitArea: { show: true } },
    yAxis: { type: 'category', data: parts.map((p) => p.partition), splitArea: { show: true } },
    visualMap: { min: 0, max: 1, calculable: true, orient: 'horizontal', left: 'center', bottom: 0, text: ['high', 'low (per metric)'] },
    series: [{ type: 'heatmap', data, label: { show: false } }],
  }
}

export function perPartitionOption(a: FileAnalytics): Opt {
  const byBytes = new Map(a.bytes_per_partition.map((b) => [b.partition, b.bytes]))
  const top = a.files_per_partition.slice(0, 40)
  return {
    tooltip: { trigger: 'axis' }, legend: { data: ['Files', 'Bytes'] }, grid: { left: 60, right: 60, top: 40, bottom: 80 },
    dataZoom: top.length > 12 ? [{ type: 'slider', height: 14, bottom: 10 }] : undefined,
    xAxis: { type: 'category', data: top.map((p) => p.partition), axisLabel: { rotate: 30 } },
    yAxis: [{ type: 'value', name: 'Files' }, { type: 'value', name: 'Bytes', axisLabel: { formatter: (v: number) => formatBytes(v, 0) } }],
    series: [{ name: 'Files', type: 'bar', data: top.map((p) => p.files) }, { name: 'Bytes', type: 'bar', yAxisIndex: 1, data: top.map((p) => byBytes.get(p.partition) ?? 0) }],
  }
}

export function growthOption(g: Growth, kind: 'size' | 'files'): Opt {
  const x = g.series.map((s) => s.snapshot_id)
  const s = (name: string, key: 'total_records' | 'total_bytes' | 'total_data_files' | 'total_delete_files', axis = 0) => ({ name, type: 'line', yAxisIndex: axis, symbolSize: 6, data: g.series.map((p) => p[key]) })
  return kind === 'size'
    ? { tooltip: { trigger: 'axis' }, legend: { data: ['Records', 'Bytes'] }, grid: { left: 70, right: 70, top: 40, bottom: 40 }, xAxis: { type: 'category', data: x }, yAxis: [{ type: 'value', name: 'Records' }, { type: 'value', name: 'Bytes', axisLabel: { formatter: (v: number) => formatBytes(v, 0) } }], series: [s('Records', 'total_records'), s('Bytes', 'total_bytes', 1)] }
    : { tooltip: { trigger: 'axis' }, legend: { data: ['Data files', 'Delete files'] }, grid: { left: 60, right: 40, top: 40, bottom: 40 }, xAxis: { type: 'category', data: x }, yAxis: { type: 'value' }, series: [s('Data files', 'total_data_files'), s('Delete files', 'total_delete_files')] }
}

export function barOption(labels: string[], values: number[], name: string, horizontal = false): Opt {
  return {
    tooltip: { trigger: 'axis' }, grid: { left: horizontal ? 110 : 50, right: 20, top: 20, bottom: 40 },
    xAxis: horizontal ? { type: 'value' } : { type: 'category', data: labels }, yAxis: horizontal ? { type: 'category', data: labels } : { type: 'value' },
    series: [{ name, type: 'bar', data: values }],
  }
}

export function pieOption(items: { name: string; value: number }[]): Opt {
  return { tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' }, legend: { bottom: 0 }, series: [{ type: 'pie', radius: '65%', data: items }] }
}

export function timelineOption(c: CommitActivity): Opt {
  const pts = c.snapshot_timeline.map((s) => [s.timestamp_ms, s.added_records ?? 0, s.snapshot_id, s.operation])
  return {
    tooltip: { formatter: (p: { data: (string | number)[] }) => `${p.data[2]} (${p.data[3]})<br/>${formatTs(p.data[0] as number)}<br/>added records: ${formatNumber(p.data[1] as number)}` },
    grid: { left: 60, right: 30, top: 30, bottom: 40 }, xAxis: { type: 'time' }, yAxis: { type: 'value', name: 'Added records' },
    series: [{ type: 'scatter', symbolSize: 12, data: pts }],
  }
}

function Tiny({ tableRef }: { tableRef: string }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'diagnostics', 'latest'], queryFn: () => diagnosticsApi.latest(tableRef), retry: false })
  const f = q.data?.findings.find((x) => x.finding_id === 'SNAP-004')
  return (
    <Section title="Tiny-commit bursts" description="From the latest persisted diagnostics run (finding SNAP-004)">
      {q.isPending ? <LoadingBlock rows={2} /> : q.error instanceof ApiError && q.error.status === 404 ? (
        <p className="text-sm text-muted-foreground">No diagnostics run yet. <Link className="text-primary underline" to={`/t/${encodeURIComponent(tableRef)}/diagnostics`}>Run diagnostics</Link> to detect bursts of tiny commits.</p>
      ) : q.isError ? <ErrorPanel error={q.error} /> : !f ? <p className="text-sm text-muted-foreground">The last diagnostics run did not include SNAP-004.</p> : (
        <div className="space-y-1.5 text-sm">
          <div className="flex items-center gap-2"><Badge variant={f.status === 'fail' ? 'warning' : f.status === 'pass' ? 'success' : 'muted'}>{f.status.replace('_', ' ')}</Badge><span>{f.description}</span></div>
          {f.evidence.length > 0 && <ul className="list-disc pl-5 text-xs text-muted-foreground">{f.evidence.map((e) => <li key={e}>{e}</li>)}</ul>}
          {f.recommendation && <p className="text-xs">Recommendation: {f.recommendation}</p>}
          {q.data?.stale && <p className="text-xs text-warning">Diagnostics are stale (metadata changed since the run).</p>}
        </div>
      )}
    </Section>
  )
}

const dayMs = 86_400_000
const toMs = (d: string, end = false) => (d ? new Date(`${d}T00:00:00Z`).getTime() + (end ? dayMs - 1 : 0) : undefined)

export default function AnalyticsPage() {
  const ref = useTableRef()
  const [sp, setSp] = useSearchParams()
  const selected = useSelectionStore((s) => s.snapshotByTable[ref] ?? null)
  const f = { from: sp.get('from') ?? '', to: sp.get('to') ?? '', partition: sp.get('partition') ?? '', fmt: sp.get('file_format') ?? '', ct: sp.get('content_type') ?? '', unit: (sp.get('unit') ?? 'day') as 'day' | 'hour' }
  const set = (k: string, v: string) => { const n = new URLSearchParams(sp); if (v) n.set(k, v); else n.delete(k); setSp(n, { replace: true }) }
  const filters = { snapshot_id: selected ?? undefined, date_from_ms: toMs(f.from), date_to_ms: toMs(f.to, true), partition: f.partition || undefined, file_format: f.fmt || undefined, content_type: f.ct || undefined }
  const files = useQuery({ queryKey: ['table', ref, 'analytics', 'files', filters], queryFn: () => analyticsApi.files(ref, filters), placeholderData: (p) => p })
  const growth = useQuery({ queryKey: ['table', ref, 'analytics', 'growth'], queryFn: () => analyticsApi.growth(ref) })
  const commits = useQuery({ queryKey: ['table', ref, 'analytics', 'commits', f.unit, filters.date_from_ms, filters.date_to_ms], queryFn: () => analyticsApi.commits(ref, f.unit, filters.date_from_ms, filters.date_to_ms) })

  const a = files.data
  const g = growth.data
  const c = commits.data
  const cats = a?.size_categories
  const heatCount = a?.partition_heatmap.length ?? 0

  return (
    <div className="space-y-4 p-4">
      <PageHeader title="Analytics" description={`Layout and activity statistics for snapshot ${a?.snapshot_id ?? selected ?? 'current'}. Every chart has a text summary and a data-table view.`} />
      <Section title="Filters" description="Snapshot comes from the global selection (header). Date range applies to files added in that window and to commit activity.">
        <div className="grid gap-3 md:grid-cols-3 xl:grid-cols-6">
          <Field label="From" htmlFor="a-from"><Input id="a-from" type="date" value={f.from} onChange={(e) => set('from', e.target.value)} /></Field>
          <Field label="To" htmlFor="a-to"><Input id="a-to" type="date" value={f.to} onChange={(e) => set('to', e.target.value)} /></Field>
          <Field label="Partition contains" htmlFor="a-part"><Input id="a-part" value={f.partition} onChange={(e) => set('partition', e.target.value)} placeholder="region=EU" /></Field>
          <Field label="File format" htmlFor="a-fmt"><Select id="a-fmt" value={f.fmt} onChange={(e) => set('file_format', e.target.value)}><option value="">Any</option><option>PARQUET</option><option>AVRO</option><option>ORC</option></Select></Field>
          <Field label="Content type" htmlFor="a-ct"><Select id="a-ct" value={f.ct} onChange={(e) => set('content_type', e.target.value)}><option value="">Data files (default)</option><option value="data">data</option><option value="position_delete">position delete</option><option value="equality_delete">equality delete</option><option value="deletion_vector">deletion vector</option></Select></Field>
          <Field label="Commit bucket" htmlFor="a-unit"><Select id="a-unit" value={f.unit} onChange={(e) => set('unit', e.target.value)}><option value="day">Day</option><option value="hour">Hour</option></Select></Field>
        </div>
      </Section>
      {files.isError && <ErrorPanel error={files.error} onRetry={() => void files.refetch()} />}
      {files.isPending && <LoadingBlock rows={4} />}
      {a && cats && (
        <div className="grid gap-4 xl:grid-cols-2">
          <ChartCard title="File size histogram" empty={a.size_histogram.every((b) => b.files === 0)} option={sizeHistogramOption(a)}
            summary={`${formatNumber(cats.total)} files across ${a.size_histogram.filter((b) => b.files > 0).length} size buckets; largest bucket: ${[...a.size_histogram].sort((x, y) => y.files - x.files)[0]?.bucket ?? 'n/a'}.`}
            table={{ headers: ['Bucket', 'Files', 'Bytes'], rows: a.size_histogram.map((b) => [b.bucket, b.files, b.bytes]) }} />
          <ChartCard title="Small / target / oversized" empty={cats.total === 0} option={categoriesOption(a)}
            summary={`${cats.small} small, ${cats.target} in target range, ${cats.oversized} oversized of ${cats.total} files (target ${formatBytes(cats.target_file_bytes, 0)}).`}
            table={{ headers: ['Category', 'Files'], rows: [['small', cats.small], ['target', cats.target], ['oversized', cats.oversized]] }} />
          <ChartCard title="Partition heatmap" description="Per-metric normalised intensity (hover for raw values)" empty={heatCount === 0} option={heatmapOption(a)} height={Math.max(260, Math.min(60, heatCount) * 22 + 90)}
            summary={`${heatCount} partitions; busiest by files: ${[...a.partition_heatmap].sort((x, y) => y.files - x.files)[0]?.partition ?? 'n/a'}.`}
            table={{ headers: ['Partition', 'Files', 'Bytes', 'Records'], rows: a.partition_heatmap.map((p) => [p.partition, p.files, p.bytes, p.records]) }} />
          <ChartCard title="Files & bytes per partition" empty={a.files_per_partition.length === 0} option={perPartitionOption(a)}
            summary={`${a.files_per_partition.length} partitions; ${formatNumber(a.files_per_partition.reduce((s, p) => s + p.files, 0))} files in total.`}
            table={{ headers: ['Partition', 'Files', 'Bytes'], rows: a.files_per_partition.map((p) => [p.partition, p.files, a.bytes_per_partition.find((b) => b.partition === p.partition)?.bytes ?? 0]) }} />
        </div>
      )}
      <div className="grid gap-4 xl:grid-cols-2">
        {growth.isError && <ErrorPanel error={growth.error} />}
        {g && (
          <>
            <ChartCard title="Growth: records & bytes" description={`Source: ${g.source}`} empty={g.series.length === 0} option={growthOption(g, 'size')}
              summary={`${g.series.length} snapshots; latest total ${formatNumber(g.series.at(-1)?.total_records)} records, ${formatBytes(g.series.at(-1)?.total_bytes)}.`}
              table={{ headers: ['Snapshot', 'Time', 'Total records', 'Total bytes'], rows: g.series.map((s) => [s.snapshot_id, formatTs(s.timestamp_ms), s.total_records, s.total_bytes]) }} />
            <ChartCard title="Growth: data & delete files" empty={g.series.length === 0} option={growthOption(g, 'files')}
              summary={`Latest: ${formatNumber(g.series.at(-1)?.total_data_files)} data files, ${formatNumber(g.series.at(-1)?.total_delete_files)} delete files.`}
              table={{ headers: ['Snapshot', 'Data files', 'Delete files'], rows: g.series.map((s) => [s.snapshot_id, s.total_data_files, s.total_delete_files]) }} />
          </>
        )}
        {commits.isError && <ErrorPanel error={commits.error} />}
        {c && (
          <>
            <ChartCard title={`Commit activity (per ${c.unit})`} empty={c.timeline.length === 0} option={barOption(c.timeline.map((t) => t.bucket), c.timeline.map((t) => t.commits), 'Commits')}
              summary={`${c.total_commits} commits in ${c.timeline.length} ${c.unit} bucket(s).`} table={{ headers: ['Bucket', 'Commits'], rows: c.timeline.map((t) => [t.bucket, t.commits]) }} />
            <ChartCard title="Operations by type" empty={c.operations.length === 0} option={pieOption(c.operations.map((o) => ({ name: o.operation, value: o.commits })))}
              summary={c.operations.map((o) => `${o.operation}: ${o.commits}`).join(', ') || 'No operations.'} table={{ headers: ['Operation', 'Commits'], rows: c.operations.map((o) => [o.operation, o.commits]) }} />
            <ChartCard title="Writers / engines" description="From snapshot summary fields (e.g. app-id)" empty={c.writers.length === 0} option={barOption(c.writers.map((w) => w.writer), c.writers.map((w) => w.commits), 'Commits', true)}
              summary={c.writers.length ? c.writers.map((w) => `${w.writer}: ${w.commits}`).join(', ') : 'No writer information recorded in snapshot summaries.'} table={{ headers: ['Writer', 'Commits'], rows: c.writers.map((w) => [w.writer, w.commits]) }} />
            <ChartCard title="Snapshot activity timeline" empty={c.snapshot_timeline.length === 0} option={timelineOption(c)}
              summary={`${c.snapshot_timeline.length} snapshots between ${formatTs(c.snapshot_timeline[0]?.timestamp_ms)} and ${formatTs(c.snapshot_timeline.at(-1)?.timestamp_ms)}.`}
              table={{ headers: ['Snapshot', 'Time', 'Operation', 'Added records', 'Added files'], rows: c.snapshot_timeline.map((s) => [s.snapshot_id, formatTs(s.timestamp_ms), s.operation, s.added_records, s.added_files]) }} />
          </>
        )}
      </div>
      <Tiny tableRef={ref} />
    </div>
  )
}
