import * as React from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, Download } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Field, Input, Select } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/tabs'
import { ErrorPanel } from '@/components/common/feedback'
import { useCapabilities } from '@/hooks/useTable'
import { formatNumber } from '@/lib/utils'

export interface DataRowsColumn { name: string; type?: string | null; source?: string }

export interface DataRowsPage {
  columns: (string | DataRowsColumn)[]
  rows: Record<string, unknown>[]
  total_rows?: number | null
  row_positions?: number[]
  deleted?: boolean[]
  scan_truncated?: boolean
  rows_scanned?: number
}

export interface DataRowsRequest { columns?: string[]; offset: number; limit: number; filters?: Record<string, unknown>; includeDeleted: boolean }

const PAGE_SIZES = [25, 50, 100, 200, 500]

export function cellText(v: unknown): string {
  if (v === null || v === undefined) return ''
  return typeof v === 'object' ? JSON.stringify(v) : String(v)
}

export function toCsv(columns: string[], rows: Record<string, unknown>[], positions?: number[]): string {
  const esc = (s: string) => (/[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s)
  const head = [...(positions ? ['row_position'] : []), ...columns].map(esc).join(',')
  const body = rows.map((r, i) => [...(positions ? [String(positions[i] ?? '')] : []), ...columns.map((c) => cellText(r[c]))].map(esc).join(','))
  return [head, ...body].join('\r\n')
}

function downloadText(text: string, filename: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/**
 * Tabular view of a data file's rows with paging, column selection, exact-value filters and CSV export of the shown page.
 * ``fetchRows`` performs the bounded server-side read; ``allColumns`` lists the selectable columns.
 */
export function DataRowsViewer({ queryKey, allColumns: givenColumns, fetchRows, filename, deletionVectorAware = false, note }: {
  queryKey: unknown[]
  allColumns?: string[]
  fetchRows: (req: DataRowsRequest) => Promise<DataRowsPage>
  filename: string
  deletionVectorAware?: boolean
  note?: React.ReactNode
}) {
  const caps = useCapabilities()
  const maxRows = caps.data?.limits.max_row_preview ?? 500
  const sizes = PAGE_SIZES.filter((s) => s <= maxRows)
  const [limit, setLimit] = React.useState(Math.min(50, maxRows))
  const [offset, setOffset] = React.useState(0)
  const [cols, setCols] = React.useState<string[]>([])
  const [filters, setFilters] = React.useState<{ col: string; val: string }[]>([])
  const [applied, setApplied] = React.useState<Record<string, unknown>>({})
  const [includeDeleted, setIncludeDeleted] = React.useState(false)
  const [showColumns, setShowColumns] = React.useState(false)

  const req: DataRowsRequest = { columns: cols.length ? cols : undefined, offset, limit, filters: Object.keys(applied).length ? applied : undefined, includeDeleted }
  const q = useQuery({ queryKey: [...queryKey, 'data-rows', req], queryFn: () => fetchRows(req), placeholderData: keepPreviousData })
  const page = q.data
  const columns = (page?.columns ?? []).map((c) => (typeof c === 'string' ? { name: c } : c))
  const names = columns.map((c) => c.name)
  const [learned, setLearned] = React.useState<string[]>([])
  React.useEffect(() => {
    if (page && !cols.length && !givenColumns) setLearned(page.columns.map((c) => (typeof c === 'string' ? c : c.name)))
  }, [page, cols.length, givenColumns])
  const allColumns = givenColumns ?? learned
  const total = page?.total_rows
  const first = page && page.rows.length ? offset + 1 : 0
  const last = page ? offset + page.rows.length : 0
  const hasNext = page ? (total != null ? last < total : page.rows.length >= limit) : false

  const applyFilters = () => {
    const f: Record<string, unknown> = {}
    for (const x of filters) if (x.col && x.val !== '') f[x.col] = x.val
    setApplied(f)
    setOffset(0)
  }

  return (
    <div className="space-y-3" data-testid="data-rows-viewer">
      {note && <p className="text-xs text-muted-foreground">{note}</p>}
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Rows per page" htmlFor="dr-limit">
          <Select id="dr-limit" className="w-24" value={limit} onChange={(e) => { setLimit(Number(e.target.value)); setOffset(0) }}>
            {(sizes.length ? sizes : [maxRows]).map((s) => <option key={s} value={s}>{s}</option>)}
          </Select>
        </Field>
        <Button size="sm" variant="outline" onClick={() => setShowColumns((v) => !v)} aria-expanded={showColumns}>
          Columns ({cols.length || allColumns.length}/{allColumns.length})
        </Button>
        {deletionVectorAware && (
          <label className="flex items-center gap-1.5 pb-2 text-xs">
            <Checkbox checked={includeDeleted} onCheckedChange={(v) => { setIncludeDeleted(v === true); setOffset(0) }} aria-label="Include deleted rows" />
            Include rows removed by the deletion vector
          </label>
        )}
        <div className="ml-auto flex items-center gap-2">
          <span className="text-xs text-muted-foreground" aria-live="polite">
            {page ? (page.rows.length ? `Rows ${formatNumber(first)}–${formatNumber(last)}` : 'No rows') : 'Loading…'}
            {total != null && ` of ${formatNumber(total)}`}
          </span>
          <Button size="sm" variant="outline" aria-label="Previous page" disabled={offset <= 0 || q.isFetching} onClick={() => setOffset(Math.max(0, offset - limit))}><ChevronLeft className="h-4 w-4" /></Button>
          <Button size="sm" variant="outline" aria-label="Next page" disabled={!hasNext || q.isFetching} onClick={() => setOffset(offset + limit)}><ChevronRight className="h-4 w-4" /></Button>
          <Button size="sm" variant="outline" disabled={!page?.rows.length} onClick={() => page && downloadText(toCsv(names, page.rows, page.row_positions), filename)}>
            <Download className="h-4 w-4" /> CSV (this page)
          </Button>
        </div>
      </div>

      {showColumns && (
        <fieldset className="rounded-md border p-2">
          <legend className="px-1 text-xs font-medium">Columns <button type="button" className="ml-2 underline" onClick={() => { setCols([]); setOffset(0) }}>all</button></legend>
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            {allColumns.map((n) => (
              <label key={n} className="flex items-center gap-1.5 text-xs">
                <Checkbox checked={cols.length === 0 || cols.includes(n)} aria-label={`Column ${n}`}
                  onCheckedChange={(v) => { setOffset(0); setCols((c) => { const base = c.length ? c : allColumns; const next = v === true ? [...base, n] : base.filter((x) => x !== n); return next.length === allColumns.length ? [] : allColumns.filter((x) => next.includes(x)) }) }} />
                {n}
              </label>
            ))}
          </div>
        </fieldset>
      )}

      <div className="space-y-1.5">
        {filters.map((f, i) => (
          <div key={i} className="flex items-center gap-2">
            <Select aria-label="Filter column" className="h-8 w-48 text-xs" value={f.col} onChange={(e) => setFilters((x) => x.map((y, j) => (j === i ? { ...y, col: e.target.value } : y)))}>{allColumns.map((n) => <option key={n}>{n}</option>)}</Select>
            <span className="text-xs">=</span>
            <Input aria-label="Filter value" className="h-8 w-48 text-xs" value={f.val} onChange={(e) => setFilters((x) => x.map((y, j) => (j === i ? { ...y, val: e.target.value } : y)))} onKeyDown={(e) => e.key === 'Enter' && applyFilters()} />
            <Button size="xs" variant="ghost" onClick={() => setFilters((x) => x.filter((_, j) => j !== i))}>Remove</Button>
          </div>
        ))}
        <div className="flex gap-2">
          <Button size="sm" variant="outline" disabled={!allColumns.length} onClick={() => setFilters((x) => [...x, { col: allColumns[0], val: '' }])}>Add filter</Button>
          {(filters.length > 0 || Object.keys(applied).length > 0) && <Button size="sm" onClick={applyFilters}>Apply filters</Button>}
          {Object.keys(applied).length > 0 && <Badge variant="outline">Filtered: {Object.entries(applied).map(([k, v]) => `${k}=${String(v)}`).join(', ')}</Badge>}
        </div>
      </div>

      {q.isError && <ErrorPanel error={q.error} />}
      {page && (
        <div className="max-h-[60vh] overflow-auto rounded-md border" data-testid="data-rows-grid">
          <table className="w-max min-w-full border-collapse text-xs">
            <caption className="sr-only">Data rows</caption>
            <thead className="sticky top-0 z-10 bg-muted">
              <tr>
                <th scope="col" className="border-b px-2 py-1.5 text-right font-medium text-muted-foreground">#</th>
                {columns.map((c) => (
                  <th key={c.name} scope="col" className="whitespace-nowrap border-b border-l px-2 py-1.5 text-left font-medium" title={c.source === 'partition' ? 'Partition value (from the transaction log, not stored in the file)' : c.source === 'missing' ? 'Not in this file (added later): NULL' : undefined}>
                    {c.name}
                    {c.type && <span className="ml-1 font-normal text-muted-foreground">{c.type}</span>}
                    {c.source === 'partition' && <Badge variant="outline" className="ml-1">partition</Badge>}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {page.rows.map((r, i) => {
                const deleted = page.deleted?.[i] === true
                return (
                  <tr key={i} className={deleted ? 'bg-destructive/10 text-destructive line-through' : 'odd:bg-background even:bg-muted/30'} title={deleted ? 'Removed by the deletion vector' : undefined}>
                    <td className="border-b px-2 py-1 text-right font-mono text-muted-foreground">{page.row_positions?.[i] ?? offset + i}</td>
                    {columns.map((c) => {
                      const v = r[c.name]
                      return (
                        <td key={c.name} className="max-w-[28rem] truncate whitespace-nowrap border-b border-l px-2 py-1 font-mono" title={cellText(v)}>
                          {v === null || v === undefined ? <span className="text-muted-foreground">NULL</span> : cellText(v)}
                        </td>
                      )
                    })}
                  </tr>
                )
              })}
              {page.rows.length === 0 && <tr><td colSpan={columns.length + 1} className="px-2 py-6 text-center text-muted-foreground">No rows match.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      {page?.scan_truncated && <p className="text-xs text-amber-600">The scan limit was reached; later rows were not read.</p>}
    </div>
  )
}
