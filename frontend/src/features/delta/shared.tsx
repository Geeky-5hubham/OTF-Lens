import { useQuery } from '@tanstack/react-query'
import { Plus, Trash2 } from 'lucide-react'
import { deltaApi } from '@/api'
import type { DeltaPredicate, DeltaSchemaField } from '@/api'
import { Button } from '@/components/ui/button'
import { Input, Select } from '@/components/ui/input'
import { formatTs } from '@/lib/utils'

export const DELTA_VERSION_LIMIT = 200

export function useDeltaVersions(tableRef: string) {
  return useQuery({ queryKey: ['table', tableRef, 'delta', 'versions', 'options'], queryFn: () => deltaApi.versions(tableRef, 0, DELTA_VERSION_LIMIT) })
}

export function useDeltaSummary(tableRef: string) {
  return useQuery({ queryKey: ['table', tableRef, 'delta', 'summary'], queryFn: () => deltaApi.summary(tableRef) })
}

/** Dropdown of loaded versions, newest first. */
export function VersionSelect({ tableRef, value, onChange, label }: { tableRef: string; value: string; onChange: (v: string) => void; label: string }) {
  const q = useDeltaVersions(tableRef)
  const items = q.data?.items ?? []
  return (
    <Select aria-label={label} className="h-8 w-64 text-xs" value={value} onChange={(e) => onChange(e.target.value)} disabled={q.isPending}>
      <option value="">Choose a version…</option>
      {items.map((v) => <option key={v.version_id} value={v.version_id}>{v.version_id} · {v.operation ?? '?'} · {formatTs(v.timestamp_ms).slice(0, 16)}{v.is_current ? ' · current' : ''}</option>)}
    </Select>
  )
}

export const OPS: { v: string; l: string }[] = [
  { v: 'eq', l: '=' }, { v: 'ne', l: '≠' }, { v: 'lt', l: '<' }, { v: 'le', l: '≤' }, { v: 'gt', l: '>' }, { v: 'ge', l: '≥' }, { v: 'in', l: 'in (a, b, …)' },
  { v: 'is_null', l: 'is null' }, { v: 'not_null', l: 'is not null' },
]

export interface PredRow { column: string; op: string; value: string }

export function buildDeltaPredicates(rows: PredRow[]): DeltaPredicate[] {
  return rows.filter((r) => r.column).map((r) => (r.op === 'is_null' || r.op === 'not_null' ? { column: r.column, op: r.op } : { column: r.column, op: r.op, value: r.value }))
}

/** Columns a predicate may reference: leaf fields only, with dotted paths for nested members. */
export function leafColumns(fields: DeltaSchemaField[], prefix = ''): string[] {
  return fields.flatMap((f) => (f.children.length > 0 ? leafColumns(f.children, `${prefix}${f.name}.`) : /^(array|map|struct)</.test(f.type) ? [] : [`${prefix}${f.name}`]))
}

export function PredicateEditor({ columns, rows, onChange, idPrefix }: { columns: string[]; rows: PredRow[]; onChange: (rows: PredRow[]) => void; idPrefix: string }) {
  const set = (i: number, p: Partial<PredRow>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...p } : r)))
  return (
    <div className="space-y-2">
      {rows.map((r, i) => (
        <div key={i} className="flex flex-wrap items-center gap-2" role="group" aria-label={`Predicate ${i + 1}`}>
          <Select aria-label={`${idPrefix} column ${i + 1}`} className="h-9 w-56" value={r.column} onChange={(e) => set(i, { column: e.target.value })}>
            <option value="">Column…</option>
            {columns.map((c) => <option key={c}>{c}</option>)}
          </Select>
          <Select aria-label={`${idPrefix} operator ${i + 1}`} className="h-9 w-40" value={r.op} onChange={(e) => set(i, { op: e.target.value })}>{OPS.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}</Select>
          <Input aria-label={`${idPrefix} value ${i + 1}`} className="w-56" disabled={r.op === 'is_null' || r.op === 'not_null'} value={r.value} onChange={(e) => set(i, { value: e.target.value })} placeholder={r.op === 'in' ? 'EU, US' : 'value'} />
          <Button size="icon" variant="ghost" aria-label="Remove predicate" onClick={() => onChange(rows.filter((_, j) => j !== i))}><Trash2 className="h-4 w-4" /></Button>
        </div>
      ))}
      <Button size="sm" variant="outline" onClick={() => onChange([...rows, { column: columns[0] ?? '', op: 'eq', value: '' }])}><Plus className="h-3.5 w-3.5" /> Add predicate</Button>
    </div>
  )
}

export function Bar({ label, files, bytes, total }: { label: string; files: number; bytes: number; total: number }) {
  const pct = total > 0 ? (files / total) * 100 : 0
  return (
    <div>
      <div className="mb-0.5 flex justify-between text-xs"><span>{label}</span><span className="tabular-nums text-muted-foreground">{files.toLocaleString()} files · {bytes.toLocaleString()} bytes</span></div>
      <div className="h-4 rounded bg-muted" role="img" aria-label={`${label}: ${files} of ${total} files`}><div className="h-full rounded bg-primary" style={{ width: `${Math.max(pct, files > 0 ? 1.5 : 0)}%` }} /></div>
    </div>
  )
}

/** Compact display of a data-file path: partition directory plus a shortened file name. */
export function shortFile(path: string): string {
  const name = path.split('/').pop() ?? path
  const dir = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : ''
  const compact = name.replace(/^part-0+-?/, '').replace(/-c000\.snappy\.parquet$/, '.parquet')
  const shown = compact.length > 40 ? `${compact.slice(0, 18)}…${compact.slice(-18)}` : compact
  return dir ? `${dir}/${shown}` : shown
}

export function hours(h: number | null | undefined): string {
  if (h == null) return 'not set'
  return h % 24 === 0 && h >= 24 ? `${h / 24} days` : `${h} hours`
}
