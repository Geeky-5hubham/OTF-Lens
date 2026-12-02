import * as React from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import type { Finding, Severity } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { SeverityBadge } from '@/components/common/badges'
import { JsonViewer } from '@/components/json/JsonViewer'
import { basename } from '@/lib/utils'
import { cn } from '@/lib/utils'

export const SEVERITY_ORDER: Severity[] = ['critical', 'high', 'medium', 'low', 'info']

/** NOT_APPLICABLE and SKIPPED are never failures; only status === 'fail' counts against the table. */
export function partitionFindings(findings: Finding[]) {
  return {
    failed: findings.filter((f) => f.status === 'fail'),
    passed: findings.filter((f) => f.status === 'pass'),
    notApplicable: findings.filter((f) => f.status === 'not_applicable'),
    skipped: findings.filter((f) => f.status === 'skipped'),
  }
}

export function groupFindings(findings: Finding[], by: 'severity' | 'category'): { key: string; items: Finding[] }[] {
  const keys = by === 'severity' ? SEVERITY_ORDER : [...new Set(findings.map((f) => f.category))].sort()
  return keys.map((k) => ({ key: k, items: findings.filter((f) => (by === 'severity' ? f.severity : f.category) === k) })).filter((g) => g.items.length > 0)
}

export function FindingCard({ f, tableRef, defaultOpen }: { f: Finding; tableRef: string; defaultOpen?: boolean }) {
  const [open, setOpen] = React.useState(!!defaultOpen)
  const base = `/t/${encodeURIComponent(tableRef)}`
  const id = React.useId()
  const muted = f.status === 'not_applicable' || f.status === 'skipped'
  return (
    <article className={cn('rounded-lg border bg-card', muted && 'opacity-80')} data-finding={f.finding_id} data-status={f.status}>
      <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen((v) => !v)} className="flex w-full items-start gap-2 p-3 text-left">
        {open ? <ChevronDown className="mt-0.5 h-4 w-4 shrink-0" /> : <ChevronRight className="mt-0.5 h-4 w-4 shrink-0" />}
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-xs text-muted-foreground">{f.finding_id}</span>
            <span className="font-medium">{f.title}</span>
            {f.status === 'fail' ? <SeverityBadge severity={f.severity} /> : <Badge variant={f.status === 'pass' ? 'success' : 'muted'}>{f.status.replace('_', ' ')}</Badge>}
            <Badge variant="outline">{f.category}</Badge>
          </span>
          <span className="mt-0.5 block text-sm text-muted-foreground">{f.description}</span>
        </span>
      </button>
      {open && (
        <div id={id} className="space-y-3 border-t px-4 py-3 text-sm">
          {f.evidence.length > 0 && <div><h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Evidence</h4><ul className="list-disc pl-5">{f.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul></div>}
          {Object.keys(f.measured).length > 0 && <div><h4 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Measured values</h4><div className="h-40 rounded border"><JsonViewer value={f.measured as never} title={`${f.finding_id} measured`} filename={`${f.finding_id}-measured.json`} /></div></div>}
          {f.why_it_matters && <div><h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Why it matters</h4><p>{f.why_it_matters}</p></div>}
          {f.impact && <div><h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Impact</h4><p>{f.impact}</p></div>}
          {f.recommendation && <div><h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Recommendation</h4><p>{f.recommendation}</p></div>}
          {f.affected_files.length > 0 && (
            <div><h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Affected files ({f.affected_files.length})</h4>
              <ul className="max-h-40 overflow-auto font-mono text-xs">{f.affected_files.slice(0, 50).map((p) => <li key={p}><Link className="text-primary hover:underline" title={p} to={`${base}/files?path=${encodeURIComponent(basename(p))}`}>{basename(p)}</Link></li>)}</ul></div>
          )}
          {f.affected_snapshots.length > 0 && (
            <div><h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Affected snapshots</h4>
              <div className="flex flex-wrap gap-1">{f.affected_snapshots.slice(0, 40).map((s) => <Link key={s} className="rounded border px-1.5 py-0.5 font-mono text-xs text-primary hover:bg-accent" to={`${base}/snapshots/${s}`}>{s}</Link>)}</div></div>
          )}
          <p className="text-[11px] text-muted-foreground">Confidence: {f.confidence}{f.affected_node ? <> · node: <Link className="text-primary underline" to={`${base}/metadata?node=${encodeURIComponent(f.affected_node)}`}>{f.affected_node}</Link></> : null} · formats: {f.applicable_formats.join(', ') || 'all'}</p>
        </div>
      )}
    </article>
  )
}
