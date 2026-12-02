import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Play } from 'lucide-react'
import { ApiError, diagnosticsApi } from '@/api'
import type { DiagnosticsReport } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/input'
import { Card, CardContent } from '@/components/ui/card'
import { PageHeader, Section } from '@/components/common/blocks'
import { EmptyState, ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { JobProgress } from '@/components/common/JobProgress'
import { Chart, ChartCard, useChartTheme } from '@/components/charts/Chart'
import { FindingCard, groupFindings, partitionFindings } from '@/features/FindingCard'
import { useTableRef } from '@/hooks/useTable'
import { trackJob } from '@/lib/jobs'
import { toastApiError } from '@/lib/errors'
import { formatIso, formatNumber, formatTs } from '@/lib/utils'
import { useJobStore, usePermission, useSelectionStore } from '@/stores'

function scoreTone(n: number) { return n >= 90 ? 'text-success' : n >= 70 ? 'text-warning' : 'text-destructive' }

export function HealthGauge({ score }: { score: number }) {
  const t = useChartTheme()
  const option = React.useMemo(() => ({
    series: [{
      type: 'gauge', min: 0, max: 100, startAngle: 200, endAngle: -20, progress: { show: true, width: 14 },
      axisLine: { lineStyle: { width: 14, color: [[0.7, '#ef4444'], [0.9, '#f59e0b'], [1, '#10b981']] } }, pointer: { show: false }, axisTick: { show: false }, splitLine: { show: false },
      axisLabel: { distance: 18, color: t.muted, fontSize: 10 }, detail: { valueAnimation: true, formatter: '{value}', fontSize: 34, color: t.fg, offsetCenter: [0, '10%'] }, data: [{ value: score }],
    }],
  }), [score, t])
  return <Chart option={option} height={190} ariaLabel={`Overall health score ${score} out of 100`} />
}

export function MethodologyPanel({ report }: { report: DiagnosticsReport }) {
  const m = report.health.methodology
  return (
    <Section title="Scoring methodology" description="Transparent scoring — no hidden factors">
      <div className="space-y-3 text-sm">
        <p>{m.summary}</p>
        <div className="grid gap-4 md:grid-cols-2">
          <div><h4 className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Penalty per failed check, by severity</h4>
            <ul className="space-y-0.5">{Object.entries(m.penalties).map(([k, v]) => <li key={k} className="flex justify-between"><span className="capitalize">{k}</span><span className="font-mono">−{v}</span></li>)}</ul></div>
          <div><h4 className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Dimension weights</h4>
            <ul className="space-y-0.5">{Object.entries(m.dimension_weights).map(([k, v]) => <li key={k} className="flex justify-between"><span className="capitalize">{k}</span><span className="font-mono">{Math.round(v * 100)}%</span></li>)}</ul></div>
        </div>
        <p className="text-xs text-muted-foreground">Not-applicable and skipped checks are excluded from scoring. Thresholds are configurable by administrators.</p>
      </div>
    </Section>
  )
}

export default function DiagnosticsPage() {
  const ref = useTableRef()
  const qc = useQueryClient()
  const canRun = usePermission('jobs:run')
  const selected = useSelectionStore((s) => s.snapshotByTable[ref] ?? null)
  const [by, setBy] = React.useState<'severity' | 'category'>('severity')
  const [jobId, setJobId] = React.useState<string | null>(null)
  const latest = useQuery({ queryKey: ['table', ref, 'diagnostics', 'latest'], queryFn: () => diagnosticsApi.latest(ref), retry: false })
  const history = useQuery({ queryKey: ['table', ref, 'diagnostics', 'history'], queryFn: () => diagnosticsApi.history(ref) })
  const status = useJobStore((s) => (jobId ? s.jobs[jobId]?.status : undefined))
  const running = status === 'queued' || status === 'running'
  const run = useMutation({
    mutationFn: () => diagnosticsApi.run(ref, { snapshot_id: selected }),
    onSuccess: async ({ job_id }) => {
      setJobId(job_id)
      const job = await trackJob(job_id, { kind: 'diagnostics', label: 'Diagnostics', tableRef: ref })
      if (job.status === 'completed') await qc.invalidateQueries({ queryKey: ['table', ref, 'diagnostics'] })
    },
    onError: (e) => toastApiError(e, 'Could not start diagnostics'),
  })
  const none = latest.error instanceof ApiError && latest.error.status === 404
  const r = latest.data
  const parts = r ? partitionFindings(r.findings) : null
  const hist = React.useMemo(() => history.data?.items.slice().reverse() ?? [], [history.data])
  const histOption = React.useMemo(() => ({
    tooltip: { trigger: 'axis' }, legend: { data: ['Overall', 'metadata', 'layout', 'delete', 'statistics'] }, grid: { left: 40, right: 20, top: 40, bottom: 30 },
    xAxis: { type: 'category', data: hist.map((h) => formatIso(h.created_at).slice(0, 16)) }, yAxis: { type: 'value', min: 0, max: 100 },
    series: [{ name: 'Overall', type: 'line', lineStyle: { width: 3 }, data: hist.map((h) => h.overall) }, ...['metadata', 'layout', 'delete', 'statistics'].map((d) => ({ name: d, type: 'line', data: hist.map((h) => h.dimensions[d] ?? null) }))],
  }), [hist])

  return (
    <div className="space-y-4 p-4">
      <PageHeader title="Diagnostics" description="Evidence-based health checks for structure, layout, snapshots, statistics and deletes. Checks that do not apply to this table are shown separately and never count as failures."
        actions={<Button onClick={() => run.mutate()} loading={run.isPending} disabled={!canRun || running}><Play className="h-4 w-4" /> {r ? 'Re-run diagnostics' : 'Run diagnostics'}</Button>} />
      {!canRun && <p className="text-xs text-muted-foreground">Your role can view results but not start runs.</p>}
      {jobId && (running || status === 'failed') && <JobProgress jobId={jobId} label="Diagnostics run" />}
      {latest.isPending ? <LoadingBlock rows={5} /> : none ? (
        <EmptyState title="No diagnostics run yet" description={`Run diagnostics to score this table${selected ? ` (snapshot ${selected})` : ''} and list actionable findings.`} action={canRun ? <Button onClick={() => run.mutate()} loading={run.isPending}><Play className="h-4 w-4" /> Run diagnostics</Button> : undefined} />
      ) : latest.isError ? <ErrorPanel error={latest.error} onRetry={() => void latest.refetch()} /> : r && parts && (
        <>
          {r.stale && <div role="alert" data-testid="stale-diagnostics" className="rounded-md border border-warning/60 bg-warning/15 px-3 py-2 text-sm"><b>Stale result.</b> The table's metadata changed after this run — re-run diagnostics to refresh.</div>}
          <div className="grid gap-4 lg:grid-cols-[18rem_1fr]">
            <Card><CardContent className="p-3 text-center"><HealthGauge score={r.health.overall} /><p className="-mt-2 text-sm font-medium">Overall health</p><p className="text-[11px] text-muted-foreground">Run #{r.run_id} · {formatIso(r.created_at)} · {formatNumber(r.duration_ms)} ms · snapshot {r.snapshot_id ?? 'current'}</p></CardContent></Card>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              {Object.entries(r.health.dimensions).map(([k, d]) => (
                <Card key={k}><CardContent className="p-3"><p className="text-xs capitalize text-muted-foreground">{k}</p><p className={`text-3xl font-semibold tabular-nums ${scoreTone(d.score)}`}>{d.score}</p>
                  <p className="text-[11px] text-muted-foreground">{d.checks_run} checks run · {d.checks_failed} failed · −{d.penalty} penalty</p></CardContent></Card>
              ))}
              <Card className="col-span-2 md:col-span-4"><CardContent className="flex flex-wrap items-center gap-3 p-3 text-sm" data-testid="finding-counts">
                <Badge variant="destructive">{parts.failed.length} failed</Badge><Badge variant="success">{parts.passed.length} passed</Badge>
                <Badge variant="muted">{parts.notApplicable.length} not applicable</Badge><Badge variant="muted">{parts.skipped.length} skipped</Badge>
                <span className="text-xs text-muted-foreground">Only failed checks reduce the score.</span>
              </CardContent></Card>
            </div>
          </div>
          <MethodologyPanel report={r} />
          <Section title={`Findings (${parts.failed.length})`} actions={<Select aria-label="Group findings by" className="h-8 w-40 text-xs" value={by} onChange={(e) => setBy(e.target.value as 'severity' | 'category')}><option value="severity">Group by severity</option><option value="category">Group by category</option></Select>}>
            {parts.failed.length === 0 ? <p className="text-sm text-success">No failed checks. 🎉</p> : (
              <div className="space-y-4">{groupFindings(parts.failed, by).map((g) => (
                <div key={g.key}><h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{g.key} ({g.items.length})</h3><div className="space-y-2">{g.items.map((f) => <FindingCard key={f.finding_id} f={f} tableRef={ref} />)}</div></div>
              ))}</div>
            )}
          </Section>
          {(parts.notApplicable.length > 0 || parts.skipped.length > 0) && (
            <Section title={`Not applicable & skipped (${parts.notApplicable.length + parts.skipped.length})`} description="These checks could not apply to this table or could not run. They are not failures and do not affect the score.">
              <div className="space-y-2">{[...parts.notApplicable, ...parts.skipped].map((f) => <FindingCard key={f.finding_id} f={f} tableRef={ref} />)}</div>
            </Section>
          )}
          <details className="rounded-lg border bg-card"><summary className="cursor-pointer px-4 py-2.5 text-sm font-medium">Passed checks ({parts.passed.length})</summary><div className="space-y-2 p-3">{parts.passed.map((f) => <FindingCard key={f.finding_id} f={f} tableRef={ref} />)}</div></details>
        </>
      )}
      <ChartCard title="Health score history" description="Persisted runs, oldest to newest" empty={hist.length === 0} option={histOption as never}
        summary={hist.length ? `${hist.length} runs; latest overall ${hist.at(-1)!.overall}, first ${hist[0].overall}.` : 'No runs yet.'}
        table={{ headers: ['Run', 'Time', 'Overall', 'Metadata', 'Layout', 'Delete', 'Statistics', 'Failed'], rows: hist.map((h) => [h.run_id, formatTs(Date.parse(`${h.created_at}Z`)), h.overall, h.dimensions.metadata ?? null, h.dimensions.layout ?? null, h.dimensions.delete ?? null, h.dimensions.statistics ?? null, h.failed]) }} />
    </div>
  )
}
