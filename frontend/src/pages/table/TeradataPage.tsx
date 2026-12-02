import { useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { AlertTriangle } from 'lucide-react'
import { teradataApi } from '@/api'
import type { TdCompatibility, TdInsights } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/tabs'
import { PageHeader, Section } from '@/components/common/blocks'
import { SeverityBadge, TdStatusBadge } from '@/components/common/badges'
import { ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { useTableRef } from '@/hooks/useTable'

export const UNVERIFIED_MESSAGE = 'No verified rule — confirm with official Teradata documentation.'

export function needsConfirmation(c: TdCompatibility): boolean {
  return c.releases.some((r) => r.requires_confirmation || r.features.some((f) => f.status === 'unknown' || f.requires_confirmation))
}

/** Renders exactly what the API returned: no status is inferred, defaulted or upgraded. */
export function TeradataMatrix({ data }: { data: TdCompatibility }) {
  return (
    <div className="space-y-4">
      {needsConfirmation(data) && (
        <div role="alert" data-testid="td-unverified-banner" className="flex items-start gap-3 rounded-lg border-2 border-warning bg-warning/15 p-4">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-warning" aria-hidden />
          <div><p className="font-semibold">{UNVERIFIED_MESSAGE}</p><p className="text-sm text-muted-foreground">Some features have status “unknown” or require confirmation for the selected release(s). OTF Lens never guesses compatibility; add verified rules under Administration → Config documents.</p></div>
        </div>
      )}
      <p className="text-xs text-muted-foreground">Rules version <b>{data.rules_version}</b> · source <b>{data.rules_source}</b>. {data.notice}</p>
      {data.releases.map((r) => (
        <Section key={r.release} title={<span className="flex flex-wrap items-center gap-2">{r.name}{r.illustrative && <Badge variant="muted">illustrative</Badge>}</span>}
          description={`Release id: ${r.release}`}
          actions={<span className="flex flex-wrap items-center gap-1.5"><Badge variant="outline">verdict: {r.verdict}</Badge>{Object.entries(r.counts).map(([k, v]) => <Badge key={k} variant="muted">{v} {k}</Badge>)}</span>}>
          <SimpleTable caption={`Compatibility matrix for ${r.name}`} dense rows={r.features} rowKey={(f) => f.feature} columns={[
            { key: 'f', header: 'Feature', cell: (f) => <span><span className="font-medium">{f.label}</span><span className="block text-[10px] text-muted-foreground">{f.category}{f.used_by_table ? ' · used by this table' : ''}</span></span> },
            { key: 's', header: 'Status', cell: (f) => <TdStatusBadge status={f.status} /> },
            { key: 'r', header: 'Release', cell: (f) => f.release_name || f.release }, { key: 'sr', header: 'Since', cell: (f) => f.since_release ?? '—' },
            { key: 'src', header: 'Source / confirmed by', cell: (f) => <span className="text-[11px]">{f.source ?? '—'}{f.confirmed_by ? ` · ${f.confirmed_by}` : ''}</span> },
            { key: 'e', header: 'Explanation', cell: (f) => <span className="text-[11px]">{f.explanation ?? '—'}{f.spec_note ? <span className="block text-muted-foreground">Spec: {f.spec_note}</span> : null}</span>, className: 'min-w-[16rem]' },
            { key: 'i', header: 'Potential impact', cell: (f) => <span className="text-[11px]">{f.potential_impact ?? '—'}</span> },
          ]} />
        </Section>
      ))}
    </div>
  )
}

function Insights({ d }: { d: TdInsights }) {
  return (
    <Section title="Insights" description="Evidence-based observations about this table (not compatibility claims)">
      {d.insights.length === 0 ? <p className="text-sm text-muted-foreground">No insights for this table.</p> : (
        <ul className="space-y-3">{d.insights.map((i) => (
          <li key={i.id} className="rounded-md border p-3"><div className="flex items-center gap-2"><SeverityBadge severity={i.severity} /><span className="font-medium">{i.title}</span></div>
            {i.evidence.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs text-muted-foreground">{i.evidence.map((e) => <li key={e}>{e}</li>)}</ul>}
            <p className="mt-1 text-sm">{i.recommendation}</p></li>
        ))}</ul>
      )}
    </Section>
  )
}

export default function TeradataPage() {
  const ref = useTableRef()
  const [sp, setSp] = useSearchParams()
  const releases = useQuery({ queryKey: ['teradata', 'releases'], queryFn: teradataApi.releases })
  const all = releases.data?.releases.map((r) => r.id) ?? []
  const picked = sp.getAll('release').filter((r) => all.includes(r))
  const effective = picked.length ? picked : all
  const toggle = (id: string) => {
    const next = effective.includes(id) ? effective.filter((x) => x !== id) : [...effective, id]
    const n = new URLSearchParams(sp)
    n.delete('release')
    next.forEach((r) => n.append('release', r))
    setSp(n, { replace: true })
  }
  const compat = useQuery({ queryKey: ['table', ref, 'teradata', 'compat', effective], queryFn: () => teradataApi.compatibility(ref, effective), enabled: releases.isSuccess && effective.length > 0 })
  const insights = useQuery({ queryKey: ['table', ref, 'teradata', 'insights', effective], queryFn: () => teradataApi.insights(ref, effective), enabled: releases.isSuccess && effective.length > 0 })
  return (
    <div className="space-y-4 p-4">
      <PageHeader title="Teradata Compatibility" description="How this table's features map to the Teradata releases you operate. Statuses come from versioned configuration, never from guesses." />
      <Section title="Releases">
        {releases.isPending ? <LoadingBlock rows={2} /> : releases.isError ? <ErrorPanel error={releases.error} /> : (
          <div className="space-y-2">
            <div className="flex flex-wrap gap-x-6 gap-y-2" role="group" aria-label="Teradata releases">
              {releases.data.releases.map((r) => (
                <label key={r.id} className="flex items-center gap-2 text-sm"><Checkbox checked={effective.includes(r.id)} onCheckedChange={() => toggle(r.id)} aria-label={r.name} />{r.name}{r.illustrative && <Badge variant="muted">illustrative</Badge>}</label>
              ))}
            </div>
            <p className="text-xs text-muted-foreground">Rules version {releases.data.rules_version} · source {releases.data.source}</p>
          </div>
        )}
      </Section>
      {effective.length === 0 && releases.isSuccess && <p className="text-sm text-muted-foreground">Select at least one release.</p>}
      {compat.isPending && effective.length > 0 ? <LoadingBlock rows={4} /> : compat.isError ? <ErrorPanel error={compat.error} onRetry={() => void compat.refetch()} /> : compat.data && <TeradataMatrix data={compat.data} />}
      {insights.data && <Insights d={insights.data} />}
      {insights.isError && <ErrorPanel error={insights.error} />}
    </div>
  )
}
