import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Plus, Trash2 } from 'lucide-react'
import { plannersApi } from '@/api'
import type { CompactionPlan, Predicate, RetentionCompare, RetentionPlan, RetentionRules, ScanPlan } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Field, Input, Select } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { PageHeader, Section, SimulationBanner, StatCard } from '@/components/common/blocks'
import { ErrorPanel, QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { JsonViewer } from '@/components/json/JsonViewer'
import { flattenFields } from '@/features/metadata/NodeDetails'
import { useTableOverview, useTableRef } from '@/hooks/useTable'
import { toastApiError } from '@/lib/errors'
import { basename, formatBytes, formatNumber, formatPercent, formatTs } from '@/lib/utils'
import { notify, useSelectionStore } from '@/stores'

const OPS: { v: Predicate['op']; l: string }[] = [
  { v: 'eq', l: '=' }, { v: 'ne', l: '≠' }, { v: 'lt', l: '<' }, { v: 'le', l: '≤' }, { v: 'gt', l: '>' }, { v: 'ge', l: '≥' }, { v: 'in', l: 'in (a, b, …)' }, { v: 'is_null', l: 'is null' }, { v: 'not_null', l: 'is not null' },
]

interface PredRow { column: string; op: Predicate['op']; value: string }

export function buildPredicates(rows: PredRow[]): Predicate[] {
  return rows.filter((r) => r.column).map((r) => {
    if (r.op === 'is_null' || r.op === 'not_null') return { column: r.column, op: r.op }
    if (r.op === 'in') return { column: r.column, op: r.op, value: r.value.split(',').map((x) => x.trim()).filter(Boolean) }
    return { column: r.column, op: r.op, value: r.value }
  })
}

function FunnelBar({ label, files, bytes, total }: { label: string; files: number; bytes: number; total: number }) {
  const pct = total > 0 ? (files / total) * 100 : 0
  return (
    <div>
      <div className="mb-0.5 flex justify-between text-xs"><span>{label}</span><span className="tabular-nums text-muted-foreground">{formatNumber(files)} files · {formatBytes(bytes)}</span></div>
      <div className="h-5 rounded bg-muted" role="img" aria-label={`${label}: ${files} of ${total} files`}><div className="h-full rounded bg-primary" style={{ width: `${Math.max(pct, files > 0 ? 1.5 : 0)}%` }} /></div>
    </div>
  )
}

function ScanTab({ tableRef }: { tableRef: string }) {
  const overview = useTableOverview(tableRef)
  const selected = useSelectionStore((s) => s.snapshotByTable[tableRef] ?? null)
  const schema = overview.data?.table.schemas.find((s) => s.schema_id === overview.data?.table.current_schema_id)
  const cols = React.useMemo(() => (schema ? flattenFields(schema.fields).filter((x) => x.f.children.length === 0).map((x) => x.path) : []), [schema])
  const [rows, setRows] = React.useState<PredRow[]>([{ column: '', op: 'eq', value: '' }])
  React.useEffect(() => { if (cols.length) setRows((r) => r.map((x) => (x.column ? x : { ...x, column: cols[0] }))) }, [cols])
  const m = useMutation({ mutationFn: () => plannersApi.scan(tableRef, buildPredicates(rows), selected), onError: (e) => toastApiError(e, 'Scan planning failed') })
  const set = (i: number, p: Partial<PredRow>) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...p } : x)))
  const p: ScanPlan | undefined = m.data
  return (
    <div className="space-y-4">
      <Section title="Predicates" description="Combined with AND. Uses partition values and column bounds from metadata only.">
        <div className="space-y-2">
          {rows.map((r, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2" role="group" aria-label={`Predicate ${i + 1}`}>
              <Select aria-label="Column" className="h-9 w-56" value={r.column} onChange={(e) => set(i, { column: e.target.value })}>{cols.map((c) => <option key={c}>{c}</option>)}</Select>
              <Select aria-label="Operator" className="h-9 w-40" value={r.op} onChange={(e) => set(i, { op: e.target.value as Predicate['op'] })}>{OPS.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}</Select>
              <Input aria-label="Value" className="w-56" disabled={r.op === 'is_null' || r.op === 'not_null'} value={r.value} onChange={(e) => set(i, { value: e.target.value })} placeholder={r.op === 'in' ? 'EU, US' : 'value'} />
              <Button size="icon" variant="ghost" aria-label="Remove predicate" onClick={() => setRows((x) => x.filter((_, j) => j !== i))} disabled={rows.length === 1}><Trash2 className="h-4 w-4" /></Button>
            </div>
          ))}
          <div className="flex gap-2"><Button size="sm" variant="outline" onClick={() => setRows((r) => [...r, { column: cols[0] ?? '', op: 'eq', value: '' }])}><Plus className="h-3.5 w-3.5" /> Add predicate</Button><Button onClick={() => m.mutate()} loading={m.isPending}>Plan scan</Button></div>
        </div>
      </Section>
      {m.isError && <ErrorPanel error={m.error} />}
      {p && (
        <>
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Estimated bytes scanned" value={formatBytes(p.estimated_bytes_scanned)} />
            <StatCard label="Estimated bytes saved" value={formatBytes(p.estimated_bytes_saved)} tone="success" />
            <StatCard label="Pruning ratio" value={formatPercent(p.pruning_ratio)} />
            <StatCard label="Applicable delete files" value={formatNumber(p.applicable_delete_files.total)} hint={`${formatBytes(p.applicable_delete_files.bytes)} · ${Object.entries(p.applicable_delete_files.by_type).map(([k, v]) => `${v} ${k}`).join(', ') || 'none'}`} />
          </div>
          <Section title="Pruning funnel" description={`${formatNumber(p.total_records)} records in ${formatNumber(p.total_candidate_files)} candidate files`}>
            <div className="space-y-2.5">
              <FunnelBar label="All candidate files" files={p.total_candidate_files} bytes={p.total_bytes} total={p.total_candidate_files} />
              <FunnelBar label="After partition pruning" files={p.total_candidate_files - p.skipped_by_partition.files} bytes={p.total_bytes - p.skipped_by_partition.bytes} total={p.total_candidate_files} />
              <FunnelBar label="After column-bounds pruning" files={p.remaining.files} bytes={p.remaining.bytes} total={p.total_candidate_files} />
              <FunnelBar label="Remaining to scan" files={p.remaining.files} bytes={p.remaining.bytes} total={p.total_candidate_files} />
            </div>
            <p className="mt-2 text-xs text-muted-foreground">Skipped by partition: {formatNumber(p.skipped_by_partition.files)} files ({formatBytes(p.skipped_by_partition.bytes)}) · by column bounds: {formatNumber(p.skipped_by_column_bounds.files)} files ({formatBytes(p.skipped_by_column_bounds.bytes)}) · remaining records: {formatNumber(p.remaining.records)}</p>
          </Section>
          <Section title="Sample of skipped files" description="Why individual files were pruned">
            <SimpleTable caption="Skipped file samples" rows={p.skipped_samples} rowKey={(s, i) => `${s.path}-${i}`} empty="No files were skipped." columns={[
              { key: 'p', header: 'File', cell: (s) => <span className="font-mono" title={s.path}>{basename(s.path)}</span> }, { key: 's', header: 'Stage', cell: (s) => <Badge variant="outline">{s.stage}</Badge> }, { key: 'r', header: 'Reason', cell: (s) => s.reason },
            ]} />
          </Section>
          <p role="note" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs"><b>Estimate.</b> {p.disclaimer}</p>
        </>
      )}
    </div>
  )
}

const DAY = 86_400_000

function RetentionTab({ tableRef }: { tableRef: string }) {
  const overview = useTableOverview(tableRef)
  const qc = useQueryClient()
  const [minKeep, setMinKeep] = React.useState('')
  const [maxDays, setMaxDays] = React.useState('')
  const [refAge, setRefAge] = React.useState('')
  const [refRules, setRefRules] = React.useState<{ ref: string; min: string; ageDays: string; refAgeDays: string }[]>([])
  const [name, setName] = React.useState('')
  const [cmp, setCmp] = React.useState<{ a: string; b: string }>({ a: '', b: '' })
  const refs = overview.data?.table.refs ?? []
  const rules = React.useMemo<RetentionRules>(() => {
    const r: RetentionRules = {}
    if (minKeep.trim() !== '' && Number(minKeep) >= 1) r.min_snapshots_to_keep = Math.floor(Number(minKeep))
    if (maxDays.trim() !== '' && Number(maxDays) >= 0) r.max_snapshot_age_ms = Math.round(Number(maxDays) * DAY)
    if (refAge.trim() !== '' && Number(refAge) >= 0) r.default_max_ref_age_ms = Math.round(Number(refAge) * DAY)
    const refsObj: Record<string, Record<string, number>> = {}
    for (const x of refRules) {
      const o: Record<string, number> = {}
      if (x.min !== '') o.min_snapshots_to_keep = Math.floor(Number(x.min))
      if (x.ageDays !== '') o.max_snapshot_age_ms = Math.round(Number(x.ageDays) * DAY)
      if (x.refAgeDays !== '') o.max_ref_age_ms = Math.round(Number(x.refAgeDays) * DAY)
      if (x.ref && Object.keys(o).length) refsObj[x.ref] = o
    }
    if (Object.keys(refsObj).length) r.refs = refsObj
    return r
  }, [minKeep, maxDays, refAge, refRules])
  const plan = useMutation({ mutationFn: () => plannersApi.retention(tableRef, rules), onError: (e) => toastApiError(e, 'Retention planning failed') })
  const sets = useQuery({ queryKey: ['table', tableRef, 'rule-sets'], queryFn: () => plannersApi.ruleSets(tableRef) })
  const save = useMutation({
    mutationFn: () => plannersApi.saveRuleSet(tableRef, name.trim(), rules),
    onSuccess: async () => { await qc.invalidateQueries({ queryKey: ['table', tableRef, 'rule-sets'] }); notify.success('Rule set saved'); setName('') },
    onError: (e) => toastApiError(e, 'Could not save rule set'),
  })
  const compare = useMutation({ mutationFn: () => plannersApi.compareRuleSets(tableRef, Number(cmp.a), Number(cmp.b)), onError: (e) => toastApiError(e, 'Comparison failed') })
  const load = (r: RetentionRules) => {
    setMinKeep(r.min_snapshots_to_keep != null ? String(r.min_snapshots_to_keep) : '')
    setMaxDays(r.max_snapshot_age_ms != null ? String(r.max_snapshot_age_ms / DAY) : '')
    setRefAge(r.default_max_ref_age_ms != null ? String(r.default_max_ref_age_ms / DAY) : '')
    setRefRules(Object.entries(r.refs ?? {}).map(([ref, o]) => ({ ref, min: o.min_snapshots_to_keep != null ? String(o.min_snapshots_to_keep) : '', ageDays: o.max_snapshot_age_ms != null ? String(o.max_snapshot_age_ms / DAY) : '', refAgeDays: o.max_ref_age_ms != null ? String(o.max_ref_age_ms / DAY) : '' })))
  }
  return (
    <div className="space-y-4">
      <Section title="Retention rules" description="Leave a field empty to fall back to the table's history.expire.* properties.">
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Min snapshots to keep" htmlFor="r-min"><Input id="r-min" type="number" min={1} value={minKeep} onChange={(e) => setMinKeep(e.target.value)} /></Field>
          <Field label="Max snapshot age (days)" htmlFor="r-age"><Input id="r-age" type="number" min={0} step="0.5" value={maxDays} onChange={(e) => setMaxDays(e.target.value)} /></Field>
          <Field label="Default max ref age (days)" htmlFor="r-refage"><Input id="r-refage" type="number" min={0} step="0.5" value={refAge} onChange={(e) => setRefAge(e.target.value)} /></Field>
        </div>
        <div className="mt-3 space-y-2">
          <h3 className="text-xs font-semibold text-muted-foreground">Per-ref rules</h3>
          {refRules.map((x, i) => (
            <div key={i} className="flex flex-wrap items-end gap-2">
              <Field label="Ref" htmlFor={`rr-${i}`}><Select id={`rr-${i}`} className="w-44" value={x.ref} onChange={(e) => setRefRules((r) => r.map((y, j) => (j === i ? { ...y, ref: e.target.value } : y)))}><option value="">—</option>{refs.map((r) => <option key={r.name}>{r.name}</option>)}</Select></Field>
              <Field label="Min keep" htmlFor={`rm-${i}`}><Input id={`rm-${i}`} type="number" min={1} className="w-24" value={x.min} onChange={(e) => setRefRules((r) => r.map((y, j) => (j === i ? { ...y, min: e.target.value } : y)))} /></Field>
              <Field label="Max snapshot age (d)" htmlFor={`ra-${i}`}><Input id={`ra-${i}`} type="number" min={0} className="w-32" value={x.ageDays} onChange={(e) => setRefRules((r) => r.map((y, j) => (j === i ? { ...y, ageDays: e.target.value } : y)))} /></Field>
              <Field label="Max ref age (d)" htmlFor={`rf-${i}`}><Input id={`rf-${i}`} type="number" min={0} className="w-32" value={x.refAgeDays} onChange={(e) => setRefRules((r) => r.map((y, j) => (j === i ? { ...y, refAgeDays: e.target.value } : y)))} /></Field>
              <Button size="icon" variant="ghost" aria-label="Remove ref rule" onClick={() => setRefRules((r) => r.filter((_, j) => j !== i))}><Trash2 className="h-4 w-4" /></Button>
            </div>
          ))}
          <Button size="sm" variant="outline" onClick={() => setRefRules((r) => [...r, { ref: refs[0]?.name ?? '', min: '', ageDays: '', refAgeDays: '' }])}><Plus className="h-3.5 w-3.5" /> Add ref rule</Button>
        </div>
        <div className="mt-4 flex flex-wrap items-end gap-2">
          <Button onClick={() => plan.mutate()} loading={plan.isPending}>Simulate retention</Button>
          <Field label="Save as rule set" htmlFor="r-name" className="w-56"><Input id="r-name" placeholder="e.g. 7-day retention" value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <Button variant="outline" onClick={() => save.mutate()} disabled={!name.trim()} loading={save.isPending}>Save</Button>
        </div>
      </Section>
      {plan.isError && <ErrorPanel error={plan.error} />}
      {plan.data && <RetentionResult plan={plan.data} />}
      <Section title="Saved rule sets" description="Compare two saved rule sets on this table">
        <QueryBoundary query={sets} rows={2}>{(d) => (
          <div className="space-y-3">
            <SimpleTable caption="Saved rule sets" rows={d.items} empty="No saved rule sets yet." rowKey={(s) => s.id} columns={[
              { key: 'n', header: 'Name', cell: (s) => s.name }, { key: 'r', header: 'Rules', cell: (s) => <span className="font-mono text-[11px]">{JSON.stringify(s.rules)}</span> },
              { key: 'a', header: '', cell: (s) => <Button size="xs" variant="outline" onClick={() => load(s.rules)}>Load</Button> },
            ]} />
            {d.items.length >= 2 && (
              <div className="flex flex-wrap items-end gap-2">
                <Field label="Rule set A" htmlFor="c-a"><Select id="c-a" className="w-48" value={cmp.a} onChange={(e) => setCmp((c) => ({ ...c, a: e.target.value }))}><option value="">—</option>{d.items.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</Select></Field>
                <Field label="Rule set B" htmlFor="c-b"><Select id="c-b" className="w-48" value={cmp.b} onChange={(e) => setCmp((c) => ({ ...c, b: e.target.value }))}><option value="">—</option>{d.items.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</Select></Field>
                <Button variant="outline" disabled={!cmp.a || !cmp.b} loading={compare.isPending} onClick={() => compare.mutate()}>Compare</Button>
              </div>
            )}
            {compare.data && <CompareResult c={compare.data} />}
          </div>
        )}</QueryBoundary>
      </Section>
    </div>
  )
}

function RetentionResult({ plan, title = 'Retention result' }: { plan: RetentionPlan; title?: string }) {
  return (
    <Section title={title} description={`${plan.total_snapshots} snapshots: ${plan.retained.length} retained, ${plan.expire.length} would expire`}>
      <div className="space-y-4">
        <div className="grid gap-3 md:grid-cols-4">
          <StatCard label="Would expire" value={plan.expire.length} tone={plan.expire.length ? 'warning' : 'default'} /><StatCard label="Retained" value={plan.retained.length} />
          <StatCard label="Estimated bytes freed" value={formatBytes(plan.estimated_bytes_freed)} tone="success" /><StatCard label="Still referenced by retained" value={formatNumber(plan.files_still_referenced_by_retained_snapshots)} hint="files protected" />
        </div>
        <p className="text-xs text-muted-foreground">Files affected: {plan.files_affected.data_and_delete_files} data/delete · {plan.files_affected.manifests} manifests · {plan.files_affected.manifest_lists} manifest lists</p>
        <div className="grid gap-4 lg:grid-cols-2">
          <div><h3 className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Retained</h3>
            <SimpleTable caption="Retained snapshots" dense rows={plan.retained} rowKey={(s) => s.snapshot_id} columns={[{ key: 'i', header: 'Snapshot', cell: (s) => <span className="font-mono">{s.snapshot_id}</span> }, { key: 'r', header: 'Reasons', cell: (s) => <span className="flex flex-wrap gap-1">{s.reasons.map((r) => <Badge key={r} variant="success">{r}</Badge>)}</span> }]} /></div>
          <div><h3 className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Would expire</h3>
            <SimpleTable caption="Snapshots that would expire" dense empty="Nothing would expire." rows={plan.expire} rowKey={(s) => s.snapshot_id} columns={[{ key: 'i', header: 'Snapshot', cell: (s) => <span className="font-mono">{s.snapshot_id}</span> }, { key: 'o', header: 'Operation', cell: (s) => s.operation ?? '—' }, { key: 't', header: 'Committed', cell: (s) => formatTs(s.timestamp_ms) }, { key: 'r', header: 'Reason', cell: () => <Badge variant="warning">outside every retention rule</Badge> }]} /></div>
        </div>
        {plan.expired_refs.length > 0 && <div><h3 className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Refs past their max age</h3><SimpleTable caption="Expired refs" dense rows={plan.expired_refs} rowKey={(r) => r.ref} columns={[{ key: 'r', header: 'Ref', cell: (r) => `${r.type}: ${r.ref}` }, { key: 's', header: 'Snapshot', cell: (r) => <span className="font-mono">{r.snapshot_id}</span> }, { key: 'a', header: 'Age (days)', align: 'right', cell: (r) => (r.age_ms / DAY).toFixed(1) }, { key: 'm', header: 'Max (days)', align: 'right', cell: (r) => (r.max_ref_age_ms / DAY).toFixed(1) }]} /></div>}
        <ul className="list-disc pl-5 text-xs text-muted-foreground">{plan.notes.map((n) => <li key={n}>{n}</li>)}</ul>
      </div>
    </Section>
  )
}

function CompareResult({ c }: { c: RetentionCompare }) {
  return (
    <div className="space-y-3">
      <div className="grid gap-3 md:grid-cols-2">
        {[c.a, c.b].map((s, i) => (
          <div key={i} className="rounded-lg border p-3 text-sm"><p className="font-semibold">{s.name}</p><p className="text-xs text-muted-foreground">{s.plan.expire.length} expire · {s.plan.retained.length} retained · {formatBytes(s.plan.estimated_bytes_freed)} freed</p></div>
        ))}
      </div>
      <div className="h-48 rounded border"><JsonViewer value={c.comparison as never} title="Rule set comparison" filename="retention-compare.json" /></div>
    </div>
  )
}

function CompactionTab({ tableRef }: { tableRef: string }) {
  const overview = useTableOverview(tableRef)
  const selected = useSelectionStore((s) => s.snapshotByTable[tableRef] ?? null)
  const tprop = Number(overview.data?.table.properties['write.target-file-size-bytes'])
  const [mib, setMib] = React.useState('')
  const [minFiles, setMinFiles] = React.useState('5')
  const m = useMutation({
    mutationFn: () => plannersApi.compaction(tableRef, { target_bytes: mib.trim() ? Math.round(Number(mib) * 1048576) : undefined, min_input_files: Math.max(1, Math.floor(Number(minFiles) || 1)), snapshot_id: selected }),
    onError: (e) => toastApiError(e, 'Compaction planning failed'),
  })
  const p: CompactionPlan | undefined = m.data
  return (
    <div className="space-y-4">
      <Section title="Compaction settings" description="Mirrors rewrite_data_files defaults; nothing is rewritten.">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Target file size (MiB)" htmlFor="k-t" hint={Number.isFinite(tprop) ? `Table property: ${formatBytes(tprop)}` : 'Default: table property or 512 MiB'}><Input id="k-t" type="number" min={1} className="w-40" value={mib} onChange={(e) => setMib(e.target.value)} /></Field>
          <Field label="Min input files per partition" htmlFor="k-m"><Input id="k-m" type="number" min={1} className="w-40" value={minFiles} onChange={(e) => setMinFiles(e.target.value)} /></Field>
          <Button onClick={() => m.mutate()} loading={m.isPending}>Plan compaction</Button>
        </div>
      </Section>
      {m.isError && <ErrorPanel error={m.error} />}
      {p && (
        <>
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Partitions to compact" value={`${p.partitions_to_compact} / ${p.partitions}`} /><StatCard label="Eligible files" value={`${formatNumber(p.eligible_files)} / ${formatNumber(p.total_data_files)}`} />
            <StatCard label="Estimated output files" value={formatNumber(p.estimated_output_files)} hint={`file count after: ${formatNumber(p.file_count_after)}`} /><StatCard label="Input bytes rewritten" value={formatBytes(p.estimated_input_bytes)} />
          </div>
          <Section title="Storage impact">
            <p className="text-sm">Temporary additional storage: <b>{formatBytes(p.estimated_storage_impact.temporary_additional_bytes)}</b> · steady-state change: <b>{formatBytes(p.estimated_storage_impact.steady_state_delta_bytes)}</b></p>
            <p className="mt-1 text-xs text-muted-foreground">{p.estimated_storage_impact.note}</p>
          </Section>
          <Section title="Per-partition plan" description={`Target ${formatBytes(p.target_file_bytes)} · eligible file size ${formatBytes(p.eligible_range_bytes[0])}–${formatBytes(p.eligible_range_bytes[1])}`}>
            <SimpleTable caption="Compaction per partition" dense rows={p.rows} rowKey={(r) => r.partition} columns={[
              { key: 'p', header: 'Partition', cell: (r) => <span className="font-mono">{r.partition || '(unpartitioned)'}</span> }, { key: 'f', header: 'Files', align: 'right', cell: (r) => r.files }, { key: 'b', header: 'Bytes', align: 'right', cell: (r) => formatBytes(r.bytes) },
              { key: 'e', header: 'Eligible', align: 'right', cell: (r) => r.eligible_files }, { key: 'w', header: 'Compact?', cell: (r) => <Badge variant={r.will_compact ? 'warning' : 'muted'}>{r.will_compact ? 'yes' : 'no'}</Badge> },
              { key: 'o', header: 'Output files', align: 'right', cell: (r) => r.estimated_output_files }, { key: 'd', header: 'Files reduced', align: 'right', cell: (r) => r.files_reduced }, { key: 'dd', header: 'Delete files dropped', align: 'right', cell: (r) => r.delete_files_dropped },
            ]} />
            {p.rows_truncated && <p className="mt-1 text-xs text-warning">Partition list truncated.</p>}
          </Section>
          <ul className="list-disc pl-5 text-xs text-muted-foreground">{p.notes.map((n) => <li key={n}>{n}</li>)}</ul>
        </>
      )}
    </div>
  )
}

export function DeleteImpactTab({ tableRef }: { tableRef: string }) {
  const selected = useSelectionStore((s) => s.snapshotByTable[tableRef] ?? null)
  const q = useQuery({ queryKey: ['table', tableRef, 'planner', 'delete-impact', selected], queryFn: () => plannersApi.deleteImpact(tableRef, selected ?? undefined, 100) })
  return (
    <QueryBoundary query={q} rows={4}>
      {(d) => !('delete_files' in d) ? (
        d.total_data_files_with_deletes === 0 && Array.isArray(d.ranked_files) && d.ranked_files.length === 0 && Array.isArray(d.notes) && d.notes.includes('No delete files in this snapshot.') ? (
          <Section title="Delete impact">
            <p className="text-sm">No delete files in this snapshot. The total data-file count is unavailable from this server version.</p>
          </Section>
        ) : <ErrorPanel error={new Error('The server returned an incomplete delete impact response.')} />
      ) : (
        <div className="space-y-4">
          <div className="grid gap-3 md:grid-cols-4">
            <StatCard label="Data files with deletes" value={`${d.total_data_files_with_deletes} / ${d.total_data_files}`} /><StatCard label="Delete files" value={d.delete_files.total} hint={`${d.delete_files.position} position · ${d.delete_files.equality} equality · ${d.delete_files.deletion_vectors} DV`} />
            <StatCard label="Unattributed position-delete rows" value={formatNumber(d.unattributed_position_delete_rows)} /><StatCard label="Position-delete files scanned" value={d.position_delete_files_scanned} />
          </div>
          <Section title="Data files ranked by delete impact">
            <SimpleTable caption="Delete impact ranking" dense empty="No data files are affected by delete files." rows={d.ranked_files} rowKey={(f) => f.path} columns={[
              { key: 'p', header: 'Data file', cell: (f) => <span className="font-mono" title={f.path}>{basename(f.path)}</span> }, { key: 'pt', header: 'Partition', cell: (f) => <span className="font-mono">{f.partition}</span> },
              { key: 'r', header: 'Records', align: 'right', cell: (f) => formatNumber(f.records) }, { key: 'pd', header: 'Position deletes', align: 'right', cell: (f) => formatNumber(f.position_deletes) },
              { key: 'dv', header: 'DV deletes', align: 'right', cell: (f) => formatNumber(f.deletion_vector_deletes) }, { key: 'ed', header: 'Equality delete files', align: 'right', cell: (f) => f.equality_delete_files },
              { key: 'k', header: 'Known deleted', align: 'right', cell: (f) => `${formatNumber(f.known_deleted_rows)} (${formatPercent(f.known_deleted_fraction)})` }, { key: 'e', header: 'Estimated deleted', align: 'right', cell: (f) => (f.estimated_deleted_rows == null ? 'unknown (equality)' : formatNumber(f.estimated_deleted_rows)) },
            ]} />
          </Section>
          <ul className="list-disc pl-5 text-xs text-muted-foreground">{d.notes.map((n) => <li key={n}>{n}</li>)}</ul>
        </div>
      )}
    </QueryBoundary>
  )
}

export default function PlannerPage() {
  const ref = useTableRef()
  const overview = useTableOverview(ref)
  const supports = overview.data?.table.capabilities.supports ?? []
  const deleteImpact = supports.includes('delete_impact')
  return (
    <div className="space-y-4 p-4">
      <PageHeader title="What-if Planner" description="Estimate the effect of scans, retention policies, compaction and deletes using metadata only." />
      <Tabs defaultValue={supports.includes('scan_planning') || !supports.length ? 'scan' : 'retention'}>
        <TabsList><TabsTrigger value="scan">Scan planning</TabsTrigger><TabsTrigger value="retention">Snapshot retention</TabsTrigger><TabsTrigger value="compaction">Compaction</TabsTrigger>{deleteImpact && <TabsTrigger value="delete">Delete impact</TabsTrigger>}</TabsList>
        <TabsContent value="scan" className="space-y-3"><SimulationBanner>Scan planning uses partition values and column bounds from metadata only.</SimulationBanner><ScanTab tableRef={ref} /></TabsContent>
        <TabsContent value="retention" className="space-y-3"><SimulationBanner>No snapshot is expired.</SimulationBanner><RetentionTab tableRef={ref} /></TabsContent>
        <TabsContent value="compaction" className="space-y-3"><SimulationBanner>No data is rewritten.</SimulationBanner><CompactionTab tableRef={ref} /></TabsContent>
        {deleteImpact && <TabsContent value="delete" className="space-y-3"><SimulationBanner>Read-only analysis of existing delete files.</SimulationBanner><DeleteImpactTab tableRef={ref} /></TabsContent>}
      </Tabs>
    </div>
  )
}
