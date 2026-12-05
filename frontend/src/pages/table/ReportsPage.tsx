import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, FileArchive, FileBarChart, FileJson, FileSpreadsheet, ShieldCheck } from 'lucide-react'
import { jobsApi, reportsApi } from '@/api'
import type { Job } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Field, Input, Select, Textarea } from '@/components/ui/input'
import { Checkbox, Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { PageHeader, Section } from '@/components/common/blocks'
import { ErrorPanel } from '@/components/common/feedback'
import { JobProgress } from '@/components/common/JobProgress'
import { JsonViewer } from '@/components/json/JsonViewer'
import { useSnapshotOptions } from '@/features/SnapshotPicker'
import { useTableRef } from '@/hooks/useTable'
import { trackJob } from '@/lib/jobs'
import { toastApiError } from '@/lib/errors'
import { formatBytes, formatTs, triggerDownload } from '@/lib/utils'
import { notify, useJobStore, usePermission } from '@/stores'

/** Starts a background job, follows it in the job tray and exposes its final result. */
export function useJobRunner(tableRef: string, kind: string, label: string) {
  const [jobId, setJobId] = React.useState<string | null>(null)
  const [done, setDone] = React.useState<Job | null>(null)
  const status = useJobStore((s) => (jobId ? s.jobs[jobId]?.status : undefined))
  const start = useMutation({
    mutationFn: async (starter: () => Promise<{ job_id: string }>) => {
      setDone(null)
      const { job_id } = await starter()
      setJobId(job_id)
      const job = await trackJob(job_id, { kind, label, tableRef })
      setDone(job)
      return job
    },
    onError: (e) => toastApiError(e, `${label} failed to start`),
  })
  return { start, jobId, done, running: start.isPending || status === 'queued' || status === 'running' }
}

export function ArtifactLink({ job }: { job: Job | null }) {
  const name = job?.status === 'completed' ? (job.result?.artifact as string | undefined) : undefined
  if (!job) return null
  if (job.status !== 'completed') return <p role="alert" className="text-sm text-destructive">{job.status === 'cancelled' ? 'Job was cancelled.' : (job.error ?? 'Job failed.')}</p>
  if (!name) return <p className="text-sm text-muted-foreground">Completed, but no artifact was produced.</p>
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-md border border-success/40 bg-success/10 p-3 text-sm" data-testid="artifact-ready">
      <span className="font-medium">Ready:</span><span className="font-mono text-xs">{name}</span>
      <span className="text-xs text-muted-foreground">{formatBytes(job.result?.bytes as number | undefined)}</span>
      <Button asChild size="sm" className="ml-auto"><a href={jobsApi.artifactUrl(name)} download={name}><Download className="h-3.5 w-3.5" /> Download</a></Button>
    </div>
  )
}

function ReportSection({ tableRef }: { tableRef: string }) {
  const canGenerate = usePermission('reports:generate')
  const [format, setFormat] = React.useState<'html' | 'pdf'>('html')
  const [storage, setStorage] = React.useState(true)
  const [diag, setDiag] = React.useState(true)
  const [cmp, setCmp] = React.useState(false)
  const opts = useSnapshotOptions(tableRef)
  const items = opts.data?.items ?? []
  const [from, setFrom] = React.useState('')
  const [to, setTo] = React.useState('')
  const run = useJobRunner(tableRef, 'report', 'Report generation')
  const zip = useJobRunner(tableRef, 'export_zip', 'Metadata ZIP export')
  const [zipDiag, setZipDiag] = React.useState(true)
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Section title={<span className="flex items-center gap-2"><FileBarChart className="h-4 w-4" /> Report (HTML / PDF)</span>} description="Self-contained report with overview, schema, snapshots, layout statistics and diagnostics.">
        <div className="space-y-3">
          <Field label="Format" htmlFor="rp-fmt"><Select id="rp-fmt" className="w-40" value={format} onChange={(e) => setFormat(e.target.value as 'html' | 'pdf')}><option value="html">HTML</option><option value="pdf">PDF</option></Select></Field>
          <label className="flex items-center gap-2 text-sm"><Checkbox checked={storage} onCheckedChange={(v) => setStorage(v === true)} aria-label="Include storage analysis" /> Include storage analysis</label>
          <label className="flex items-center gap-2 text-sm"><Checkbox checked={diag} onCheckedChange={(v) => setDiag(v === true)} aria-label="Include diagnostics" /> Include diagnostics</label>
          <label className="flex items-center gap-2 text-sm"><Checkbox checked={cmp} onCheckedChange={(v) => setCmp(v === true)} aria-label="Include snapshot comparison" /> Include a snapshot comparison</label>
          {cmp && (
            <div className="flex gap-2">
              <Select aria-label="Compare from" className="w-56 text-xs" value={from} onChange={(e) => setFrom(e.target.value)}><option value="">From…</option>{items.map((s) => <option key={s.version_id} value={s.version_id}>{s.version_id} · {formatTs(s.timestamp_ms).slice(0, 10)}</option>)}</Select>
              <Select aria-label="Compare to" className="w-56 text-xs" value={to} onChange={(e) => setTo(e.target.value)}><option value="">To…</option>{items.map((s) => <option key={s.version_id} value={s.version_id}>{s.version_id} · {formatTs(s.timestamp_ms).slice(0, 10)}</option>)}</Select>
            </div>
          )}
          <Button disabled={!canGenerate || run.running || (cmp && (!from || !to))} loading={run.start.isPending} onClick={() => run.start.mutate(() => reportsApi.create(tableRef, { format, include_storage: storage, include_diagnostics: diag, compare_snapshots: cmp && from && to ? [from, to] : undefined, background: true }))}>Generate report</Button>
          {!canGenerate && <p className="text-xs text-muted-foreground">Your role cannot generate reports.</p>}
          {run.jobId && <JobProgress jobId={run.jobId} label="Report generation" />}
          <ArtifactLink job={run.done} />
        </div>
      </Section>
      <Section title={<span className="flex items-center gap-2"><FileArchive className="h-4 w-4" /> Metadata ZIP</span>} description="metadata.json, decoded manifests, file inventories and sanitized configuration.">
        <div className="space-y-3">
          <label className="flex items-center gap-2 text-sm"><Checkbox checked={zipDiag} onCheckedChange={(v) => setZipDiag(v === true)} aria-label="Include diagnostics in ZIP" /> Include diagnostics</label>
          <Button disabled={zip.running} loading={zip.start.isPending} onClick={() => zip.start.mutate(() => reportsApi.zip(tableRef, zipDiag))}>Export ZIP</Button>
          {zip.jobId && <JobProgress jobId={zip.jobId} label="Metadata ZIP export" />}
          <ArtifactLink job={zip.done} />
        </div>
      </Section>
    </div>
  )
}

function DirectExports({ tableRef }: { tableRef: string }) {
  const canDownload = usePermission('downloads:files')
  const opts = useSnapshotOptions(tableRef)
  const items = opts.data?.items ?? []
  const [from, setFrom] = React.useState('')
  const [to, setTo] = React.useState('')
  const links = [
    { k: 'files.csv' as const, icon: <FileSpreadsheet className="h-4 w-4" />, d: 'All manifest entries for the current snapshot' }, { k: 'snapshots.csv' as const, icon: <FileSpreadsheet className="h-4 w-4" />, d: 'Snapshot list with counters' },
    { k: 'metadata.json' as const, icon: <FileJson className="h-4 w-4" />, d: 'Current metadata.json as parsed' }, { k: 'diagnostics.json' as const, icon: <FileJson className="h-4 w-4" />, d: 'Diagnostics run as JSON (runs checks)' },
  ]
  return (
    <Section title="Direct exports" description="Streamed downloads (CSV / JSON).">
      {!canDownload && <p className="text-sm text-muted-foreground">Your role cannot download exports.</p>}
      <ul className="grid gap-2 md:grid-cols-2">
        {links.map((l) => (
          <li key={l.k} className="flex items-center gap-2 rounded-md border p-2.5 text-sm">{l.icon}<div className="min-w-0 flex-1"><p className="font-medium">{l.k}</p><p className="text-xs text-muted-foreground">{l.d}</p></div>
            <Button asChild size="sm" variant="outline" disabled={!canDownload}><a href={canDownload ? reportsApi.url(tableRef, l.k) : undefined} download aria-disabled={!canDownload}><Download className="h-3.5 w-3.5" /> Download</a></Button></li>
        ))}
        <li className="rounded-md border p-2.5 text-sm md:col-span-2">
          <p className="mb-2 flex items-center gap-2 font-medium"><FileJson className="h-4 w-4" /> diff.json <span className="text-xs font-normal text-muted-foreground">Snapshot diff export</span></p>
          <div className="flex flex-wrap gap-2">
            <Select aria-label="Diff from" className="w-56 text-xs" value={from} onChange={(e) => setFrom(e.target.value)}><option value="">From…</option>{items.map((s) => <option key={s.version_id} value={s.version_id}>{s.version_id}</option>)}</Select>
            <Select aria-label="Diff to" className="w-56 text-xs" value={to} onChange={(e) => setTo(e.target.value)}><option value="">To…</option>{items.map((s) => <option key={s.version_id} value={s.version_id}>{s.version_id}</option>)}</Select>
            <Button asChild size="sm" variant="outline" disabled={!canDownload || !from || !to}><a href={canDownload && from && to ? reportsApi.diffUrl(tableRef, from, to) : undefined} download aria-disabled={!from || !to}><Download className="h-3.5 w-3.5" /> Download</a></Button>
          </div>
        </li>
      </ul>
    </Section>
  )
}

function GoldenSection({ tableRef }: { tableRef: string }) {
  const qc = useQueryClient()
  const [name, setName] = React.useState('')
  const [incl, setIncl] = React.useState(false)
  const [tol, setTol] = React.useState('0')
  const [pasted, setPasted] = React.useState('')
  const [useName, setUseName] = React.useState('')
  const goldens = useQuery({ queryKey: ['goldens'], queryFn: reportsApi.goldens })
  const exportM = useMutation({
    mutationFn: () => reportsApi.golden(tableRef, name.trim() || undefined, incl),
    onSuccess: async () => { if (name.trim()) { await qc.invalidateQueries({ queryKey: ['goldens'] }); notify.success('Golden fixture saved', name.trim()) } },
    onError: (e) => toastApiError(e, 'Golden export failed'),
  })
  const compareM = useMutation({
    mutationFn: () => {
      let golden: Record<string, unknown> | undefined
      if (pasted.trim()) {
        try { golden = JSON.parse(pasted) as Record<string, unknown> } catch { throw new Error('Pasted golden JSON is not valid JSON') }
      }
      return reportsApi.goldenCompare(tableRef, { golden, name: golden ? undefined : useName || undefined, tolerance: Math.min(1, Math.max(0, Number(tol) || 0)), include_diagnostics: incl })
    },
    onError: (e) => toastApiError(e, 'Golden comparison failed'),
  })
  return (
    <Section title={<span className="flex items-center gap-2"><ShieldCheck className="h-4 w-4" /> Golden metadata (regression fixtures)</span>} description="A sanitized, deterministic representation of the table's metadata for regression checks.">
      <div className="space-y-4">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Save as (optional name)" htmlFor="g-name" className="w-60"><Input id="g-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="orders-baseline" /></Field>
          <label className="flex items-center gap-2 pb-2 text-sm"><Checkbox checked={incl} onCheckedChange={(v) => setIncl(v === true)} aria-label="Include diagnostics in golden" /> Include diagnostics</label>
          <Button variant="outline" onClick={() => exportM.mutate()} loading={exportM.isPending}>Export golden</Button>
          {exportM.data && <Button variant="outline" onClick={() => triggerDownload(`${name.trim() || 'golden'}.json`, JSON.stringify(exportM.data, null, 2), 'application/json')}><Download className="h-3.5 w-3.5" /> Download JSON</Button>}
        </div>
        {exportM.data && <div className="h-56 rounded border"><JsonViewer value={exportM.data as never} title="Golden metadata" filename="golden.json" /></div>}
        <div className="grid gap-3 border-t pt-4 md:grid-cols-2">
          <Field label="Compare with saved golden" htmlFor="g-saved"><Select id="g-saved" value={useName} onChange={(e) => setUseName(e.target.value)}><option value="">—</option>{goldens.data?.items.map((g) => <option key={g.name} value={g.name}>{g.name} (by {g.created_by})</option>)}</Select></Field>
          <Field label="Tolerance (0–1, numeric drift)" htmlFor="g-tol"><Input id="g-tol" type="number" min={0} max={1} step="0.01" value={tol} onChange={(e) => setTol(e.target.value)} /></Field>
          <Field label="…or paste golden JSON" htmlFor="g-paste" className="md:col-span-2"><Textarea id="g-paste" rows={4} value={pasted} onChange={(e) => setPasted(e.target.value)} /></Field>
          <div><Button onClick={() => compareM.mutate()} loading={compareM.isPending} disabled={!useName && !pasted.trim()}>Compare with current metadata</Button></div>
        </div>
        {compareM.isError && <ErrorPanel error={compareM.error} />}
        {compareM.data && <div className="h-64 rounded border"><JsonViewer value={compareM.data as never} title="Golden comparison" filename="golden-compare.json" /></div>}
        <div className="rounded-md border bg-muted/40 p-3 text-xs">
          <p className="mb-1 font-medium">CI usage</p>
          <p>Export a golden file from a known-good table, commit it, and compare in CI via the API:</p>
          <pre className="mt-1 overflow-auto rounded bg-card p-2 font-mono">{`curl -sS -X POST "$OTFLENS_URL/api/v1/tables/<table_ref>/golden/compare" \\\n  -H "Authorization: Bearer $OTFLENS_TOKEN" -H "Content-Type: application/json" \\\n  -d '{"name":"orders-baseline","tolerance":0.0}'`}</pre>
        </div>
      </div>
    </Section>
  )
}

export default function ReportsPage() {
  const ref = useTableRef()
  return (
    <div className="space-y-4 p-4">
      <PageHeader title="Reports & exports" description="Download a point-in-time table report to share, export metadata for analysis, or save a golden baseline for regression checks. Unlike an investigation, a report is a downloaded artifact, not a bookmark to resume your view." />
      <Tabs defaultValue="reports">
        <TabsList><TabsTrigger value="reports">Reports</TabsTrigger><TabsTrigger value="exports">Exports</TabsTrigger><TabsTrigger value="golden">Golden metadata</TabsTrigger></TabsList>
        <TabsContent value="reports"><ReportSection tableRef={ref} /></TabsContent>
        <TabsContent value="exports"><DirectExports tableRef={ref} /></TabsContent>
        <TabsContent value="golden"><GoldenSection tableRef={ref} /></TabsContent>
      </Tabs>
    </div>
  )
}
