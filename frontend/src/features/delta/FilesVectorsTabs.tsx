import * as React from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { deltaApi } from '@/api'
import type { DeltaDvListItem, DeltaFile, DeltaFilesPage, DeltaFilesQuery, DeltaGroupsPage } from '@/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Field, Input, Select } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/tabs'
import { CopyButton, KeyValue, Section } from '@/components/common/blocks'
import { QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { DataRowsViewer } from '@/components/common/DataRowsViewer'
import { JsonViewer } from '@/components/json/JsonViewer'
import { toastApiError } from '@/lib/errors'
import { formatBytes, formatNumber, formatPercent, formatTs } from '@/lib/utils'
import { shortFile } from './shared'

const PAGE = 50

function FileDetail({ tableRef, path, version }: { tableRef: string; path: string; version: string | null }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'file', path], queryFn: () => deltaApi.fileDetail(tableRef, path) })
  const footer = useMutation({ mutationFn: () => deltaApi.footer(tableRef, path), onError: (e) => toastApiError(e, 'Could not read the Parquet footer') })
  return (
    <QueryBoundary query={q} rows={4}>
      {(d) => (
        <div className="space-y-3" data-testid="delta-file-detail">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="min-w-0 truncate font-mono text-sm" title={d.path}>{d.path}</h3>
            <CopyButton text={d.path} label="Copy path" />
            <Badge variant={d.state === 'live' ? 'success' : 'outline'}>{d.state}</Badge>
            <Button size="sm" variant="outline" className="ml-auto" onClick={() => footer.mutate()} loading={footer.isPending}>Inspect Parquet footer</Button>
          </div>
          {d.file && (
            <KeyValue items={[
              { label: 'Size', value: formatBytes(d.file.size_bytes) }, { label: 'Rows in file', value: d.file.num_records == null ? '—' : formatNumber(d.file.num_records) },
              { label: 'Rows after deletion vector', value: d.file.logical_records == null ? '—' : formatNumber(d.file.logical_records) },
              { label: 'Entered the table in version', value: d.file.version_added ?? '—' }, { label: 'Last changed in version', value: d.file.version_changed },
              { label: 'Partition', value: Object.entries(d.file.partition).map(([k, v]) => `${k}=${v ?? 'NULL'}`).join(', ') || 'none' },
              { label: 'Written (file time)', value: formatTs(d.file.modification_time_ms) }, { label: 'Statistics', value: d.file.has_stats ? 'present' : 'missing' },
            ]} />
          )}
          {d.storage && (
            <p className="text-xs" data-testid="delta-file-storage">
              Object storage: {d.storage.error ? <span className="text-destructive">{d.storage.error}</span> : d.storage.exists ? <>found, {formatBytes(d.storage.size_bytes)}{d.storage.size_matches_log === false && <b className="text-destructive"> — size differs from the log</b>}</> : <b className="text-destructive">missing</b>}
            </p>
          )}
          {d.file?.deletion_vector_error && <p role="alert" className="text-xs text-destructive">Deletion vector descriptor is invalid: {d.file.deletion_vector_error}</p>}
          <Section title="Data rows" description="Table rows held in this file: logical column names, partition values from the log, and rows removed by the deletion vector hidden unless you include them.">
            <DataRowsViewer
              queryKey={['table', tableRef, 'delta', 'file', path, version]}
              filename={`${shortFile(d.path).replace(/\.[^.]+$/, '')}-rows.csv`}
              deletionVectorAware={Boolean(d.file?.deletion_vector)}
              fetchRows={(r) => deltaApi.fileRows(tableRef, path, { version: version ?? undefined, columns: r.columns, offset: r.offset, limit: r.limit, filters: r.filters, includeDeleted: r.includeDeleted })}
            />
          </Section>
          <Section title="Add / remove history">
            <SimpleTable caption="File history" dense rows={d.history} rowKey={(h, i) => `${h.version}-${h.action}-${i}`} empty="No actions found."
              columns={[
                { key: 'v', header: 'Version', cell: (h) => h.version }, { key: 'a', header: 'Action', cell: (h) => <Badge variant={h.action === 'add' ? 'success' : 'outline'}>{h.action}</Badge> },
                { key: 'o', header: 'Operation', cell: (h) => h.operation ?? '—' }, { key: 't', header: 'Time', cell: (h) => formatTs(h.timestamp_ms) },
                { key: 'd', header: 'Deletion vector', cell: (h) => (h.deletion_vector ? <Badge variant="warning">{String(h.deletion_vector.cardinality ?? '?')} rows</Badge> : '') },
              ]} />
          </Section>
          {d.file?.stats && <JsonViewer value={d.file.stats as never} title="File statistics" filename="delta-file-stats.json" height={220} />}
          {footer.data && <JsonViewer value={footer.data as never} title="Parquet footer" filename="parquet-footer.json" height={300} />}
        </div>
      )}
    </QueryBoundary>
  )
}

export function FilesTab({ tableRef, version }: { tableRef: string; version: string | null }) {
  const [path, setPath] = React.useState('')
  const [partition, setPartition] = React.useState('')
  const [dv, setDv] = React.useState('')
  const [sort, setSort] = React.useState('path')
  const [desc, setDesc] = React.useState(false)
  const [group, setGroup] = React.useState('')
  const [status, setStatus] = React.useState<'active' | 'removed' | 'all'>('active')
  const [offset, setOffset] = React.useState(0)
  const [open, setOpen] = React.useState<string | null>(null)
  const query: DeltaFilesQuery = { version: version ?? undefined, status, path: path || undefined, partition: partition || undefined, has_deletion_vector: dv === '' ? undefined : dv === 'yes', sort, desc, offset, limit: PAGE }
  const files = useQuery<DeltaFilesPage | DeltaGroupsPage>({ queryKey: ['table', tableRef, 'delta', 'files', query, group], queryFn: () => (group ? deltaApi.groups(tableRef, { ...query, group_by: group, sort: sort === 'path' ? 'key' : sort }) : deltaApi.files(tableRef, query)), placeholderData: (p) => p })
  const reset = <T,>(set: (v: T) => void) => (v: T) => { set(v); setOffset(0) }
  return (
    <div className="space-y-4">
      <Section title="Data files" description={`${status === 'active' ? 'Active files' : status === 'removed' ? 'Inactive (removed) files' : 'Active and removed files'} as of ${version ? `version ${version}` : 'the current version'}. A removed file was dropped from the table by a remove action but may still sit in storage until VACUUM deletes it. Row counts are after deletion vectors.`}>
        <div className="mb-3 grid gap-2 md:grid-cols-3 xl:grid-cols-7">
          <Field label="Show" htmlFor="df-status"><Select id="df-status" value={status} onChange={(e) => reset(setStatus)(e.target.value as 'active' | 'removed' | 'all')}><option value="active">Active files</option><option value="removed">Inactive (removed) files</option><option value="all">Active and removed</option></Select></Field>
          <Field label="Path contains" htmlFor="df-path"><Input id="df-path" value={path} onChange={(e) => reset(setPath)(e.target.value)} placeholder="part-0000" /></Field>
          <Field label="Partition contains" htmlFor="df-part"><Input id="df-part" value={partition} onChange={(e) => reset(setPartition)(e.target.value)} placeholder="region=EU" /></Field>
          <Field label="Deletion vector" htmlFor="df-dv"><Select id="df-dv" value={dv} onChange={(e) => reset(setDv)(e.target.value)}><option value="">Any</option><option value="yes">With a vector</option><option value="no">Without</option></Select></Field>
          <Field label="Sort by" htmlFor="df-sort"><Select id="df-sort" value={sort} onChange={(e) => reset(setSort)(e.target.value)}>
            <option value="path">Path</option><option value="size">Size</option><option value="records">Rows</option><option value="version">Version added</option><option value="deleted_rows">Deleted rows</option><option value="modified">File time</option>
          </Select></Field>
          <Field label="Group by" htmlFor="df-group"><Select id="df-group" value={group} onChange={(e) => reset(setGroup)(e.target.value)}><option value="">No grouping</option><option value="partition">Partition</option><option value="version">Version added</option><option value="deletion_vector">Deletion vector</option></Select></Field>
          <label className="flex items-end gap-2 pb-2 text-sm"><Checkbox checked={desc} onCheckedChange={(v) => reset(setDesc)(v === true)} aria-label="Descending" /> Descending</label>
        </div>
        <QueryBoundary query={files} rows={6}>
          {(page) => (
            <>
              {'grouped_by' in page ? (
                <SimpleTable caption="File groups" dense rows={page.items} rowKey={(g) => g.key} empty="No files match."
                  columns={[{ key: 'k', header: 'Group', cell: (g) => <span className="font-mono">{g.key}</span> }, { key: 'f', header: 'Files', align: 'right', cell: (g) => formatNumber(g.files) },
                    { key: 'b', header: 'Size', align: 'right', cell: (g) => formatBytes(g.bytes) }, { key: 'a', header: 'Average file', align: 'right', cell: (g) => formatBytes(g.avg) },
                    { key: 'r', header: 'Rows', align: 'right', cell: (g) => formatNumber(g.records) }]} />
              ) : (
                <SimpleTable caption="Delta data files" dense rows={page.items as DeltaFile[]} rowKey={(f) => f.path} onRowClick={(f) => setOpen(f.path)} empty="No files match."
                  columns={[
                    { key: 'p', header: 'File', cell: (f) => <span className={f.path === open ? 'font-mono font-semibold text-primary' : 'font-mono'} title={f.path}>{shortFile(f.path)}</span> },
                    { key: 'pk', header: 'Partition', cell: (f) => f.partition_key || '—' },
                    { key: 's', header: 'Size', align: 'right', cell: (f) => formatBytes(f.size_bytes) },
                    { key: 'r', header: 'Rows', align: 'right', cell: (f) => (f.logical_records == null ? '—' : formatNumber(f.logical_records)) },
                    { key: 'v', header: 'Added in', align: 'right', cell: (f) => f.version_added ?? '—' },
                    ...(status === 'active' ? [] : [
                      { key: 'stt', header: 'Status', cell: (f: DeltaFile) => <Badge variant={f.status === 'removed' ? 'outline' : 'success'}>{f.status ?? 'active'}</Badge> },
                      { key: 'rm', header: 'Removed in', align: 'right' as const, cell: (f: DeltaFile) => (f.status === 'removed' ? <span title={f.deletion_timestamp_ms ? formatTs(f.deletion_timestamp_ms) : undefined}>{f.removed_in_version ?? '—'}</span> : '') },
                    ]),
                    { key: 'd', header: 'Deleted rows', cell: (f) => (f.has_deletion_vector ? <Badge variant={(f.deleted_ratio ?? 0) >= 0.3 ? 'destructive' : 'warning'}>{formatNumber(f.deleted_rows)}{f.deleted_ratio != null ? ` (${formatPercent(f.deleted_ratio, 0)})` : ''}</Badge> : f.deletion_vector_error ? <Badge variant="destructive">invalid</Badge> : '') },
                    { key: 'st', header: 'Stats', cell: (f) => (f.has_stats ? '' : <Badge variant="outline">none</Badge>) },
                  ]} />
              )}
              <div className="mt-2 flex items-center justify-between text-xs text-muted-foreground">
                <span>{formatNumber(page.total)} {'grouped_by' in page ? 'groups' : 'files'}</span>
                <span className="flex gap-2">
                  <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
                  <Button size="sm" variant="outline" disabled={offset + PAGE >= page.total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
                </span>
              </div>
            </>
          )}
        </QueryBoundary>
      </Section>
      {open && <Section title="File detail"><FileDetail tableRef={tableRef} path={open} version={version} /></Section>}
    </div>
  )
}

function VectorRow({ tableRef, item, version }: { tableRef: string; item: DeltaDvListItem; version: string }) {
  const m = useMutation({ mutationFn: () => deltaApi.inspectVector(tableRef, item.path, version), onError: (e) => toastApiError(e, 'Could not verify the deletion vector') })
  const bytes = useMutation({ mutationFn: () => deltaApi.vectorBytes(tableRef, item.path, version), onError: (e) => toastApiError(e, 'Could not read the vector bytes') })
  const rows = useMutation({ mutationFn: () => deltaApi.vectorRows(tableRef, item.path, version), onError: (e) => toastApiError(e, 'Could not read deleted rows') })
  const r = m.data
  return (
    <div className="rounded-md border p-3" data-testid="delta-dv-row">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 truncate font-mono text-xs" title={item.path}>{shortFile(item.path)}</span>
        <Badge variant="outline">{item.storage_type ?? 'unknown'}</Badge>
        <Badge variant="warning">{formatNumber(item.deleted_rows)} of {item.num_records == null ? '?' : formatNumber(item.num_records)} rows{item.deleted_ratio != null ? ` (${formatPercent(item.deleted_ratio, 1)})` : ''}</Badge>
        <Button size="sm" variant="outline" className="ml-auto" onClick={() => m.mutate()} loading={m.isPending}>Verify bitmap</Button>
        <Button size="sm" variant="outline" onClick={() => bytes.mutate()} loading={bytes.isPending}>Show raw bytes</Button>
        <Button size="sm" variant="outline" onClick={() => rows.mutate()} loading={rows.isPending}>Show deleted rows</Button>
      </div>
      {item.location && <p className="mt-1 break-all font-mono text-[11px] text-muted-foreground">{item.location}</p>}
      {item.deletion_vector_error && <p role="alert" className="mt-1 text-xs text-destructive">{item.deletion_vector_error}</p>}
      {r?.error && <p role="alert" className="mt-2 text-xs text-destructive">{r.error.message}{r.error.hint ? ` — ${r.error.hint}` : ''}</p>}
      {r?.decoded && (
        <div className="mt-2 space-y-1 text-xs" data-testid="delta-dv-result">
          <p>{r.decoded.healthy ? <Badge variant="success">verified</Badge> : <Badge variant="destructive">inconsistent</Badge>} {formatNumber(r.decoded.cardinality)} rows decoded{r.decoded.max_position != null ? `, highest row index ${formatNumber(r.decoded.max_position)}` : ''}.</p>
          <ul className="list-disc pl-5 text-muted-foreground">
            <li>Checksum: {r.decoded.crc_valid == null ? 'not applicable (inline vector)' : r.decoded.crc_valid ? 'valid' : 'MISMATCH'}</li>
            <li>Row count matches descriptor: {r.decoded.cardinality_matches ? 'yes' : 'NO'}</li>
            <li>Stored size matches descriptor: {r.decoded.size_valid ? 'yes' : 'NO'}</li>
            {r.decoded.max_row_index_matches != null && <li>Within maxRowIndex: {r.decoded.max_row_index_matches ? 'yes' : 'NO'}</li>}
          </ul>
          <p className="font-mono text-[11px] text-muted-foreground">Deleted row ranges: {r.decoded.ranges.slice(0, 20).map(([a, b]) => (a === b ? `${a}` : `${a}–${b}`)).join(', ')}{r.decoded.ranges.length > 20 ? ' …' : ''}</p>
        </div>
      )}
      {bytes.isError && <p role="alert" className="mt-2 text-xs text-destructive">{bytes.error.message}</p>}
      {bytes.data && <div className="mt-3 space-y-1" data-testid="delta-dv-bytes">
        <p className="text-xs">Raw {bytes.data.kind}, starting at byte offset 0: {formatNumber(bytes.data.shown_bytes)} of {formatNumber(bytes.data.size_bytes)} bytes{bytes.data.truncated ? ' (truncated)' : ''}.{bytes.data.location == null ? ' Inline vectors have no separate file.' : ''}</p>
        <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono text-xs">{bytes.data.hex.match(/.{1,2}/g)?.join(' ')}</pre>
      </div>}
      {rows.isError && <p role="alert" className="mt-2 text-xs text-destructive">{rows.error.message}</p>}
      {rows.data && <div className="mt-3 space-y-1" data-testid="delta-dv-rows">
        <p className="text-xs">Deleted rows from the physical Parquet file, version {rows.data.version}. Showing {rows.data.rows.length} of {formatNumber(rows.data.total_deleted)}{rows.data.scan_limit_reached ? ' (scan limit reached)' : rows.data.output_limit_reached ? ' (1 MiB output limit reached)' : rows.data.truncated ? ` (preview limited to ${rows.data.row_limit})` : ''}. Partition values are listed separately. Binary column values are limited to 64 bytes; nested collection field names may be physical names.</p>
        <JsonViewer value={{ partition: rows.data.partition, rows: rows.data.rows } as never} title="Deleted row values" filename="delta-deleted-rows.json" height={220} />
      </div>}
    </div>
  )
}

export function VectorsTab({ tableRef, version }: { tableRef: string; version: string | null }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'vectors', version], queryFn: () => deltaApi.deletionVectors(tableRef, version ?? undefined) })
  return (
    <Section title="Deletion vectors" description="A deletion vector hides deleted rows of a data file without rewriting it. Verify checks the bitmap; Show deleted rows exposes values still stored in the underlying file.">
      <QueryBoundary query={q} rows={4}>
        {(d) => d.files_with_vectors === 0 ? <p className="py-4 text-center text-sm text-muted-foreground">No active file has a deletion vector in this version.</p> : (
          <div className="space-y-2">
            <p className="text-sm">{formatNumber(d.files_with_vectors)} file(s) carry vectors, hiding {formatNumber(d.deleted_rows)} rows.{d.truncated ? ' Showing the largest.' : ''}</p>
            {d.items.map((i) => <VectorRow key={`${d.version}-${i.path}`} tableRef={tableRef} item={i} version={d.version} />)}
          </div>
        )}
      </QueryBoundary>
    </Section>
  )
}
