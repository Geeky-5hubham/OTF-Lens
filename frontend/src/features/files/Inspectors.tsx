import * as React from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Download } from 'lucide-react'
import { filesApi } from '@/api'
import type { DeleteInspect, FileRef, ParquetInfo, PuffinInfo } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, Input, Select } from '@/components/ui/input'
import { Checkbox, Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { CopyButton, KeyValue } from '@/components/common/blocks'
import { ErrorPanel, QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { JsonViewer } from '@/components/json/JsonViewer'
import { useCapabilities } from '@/hooks/useTable'
import { basename, formatBytes, formatNumber, formatPercent } from '@/lib/utils'
import { usePermission } from '@/stores'

export type InspectorKind = 'parquet' | 'puffin' | 'delete'

export function inspectorFor(file: { path: string; file_type?: string }): InspectorKind | null {
  const t = file.file_type
  if (t === 'position_delete' || t === 'equality_delete' || t === 'deletion_vector') return 'delete'
  const p = file.path.toLowerCase()
  if (p.endsWith('.puffin') || p.endsWith('.stats')) return 'puffin'
  if (p.endsWith('.parquet') || p.endsWith('.parq') || t === 'data') return 'parquet'
  return null
}

function ParquetFooter({ info }: { info: ParquetInfo }) {
  return (
    <div className="space-y-4">
      <KeyValue items={[
        { label: 'Created by', value: info.created_by }, { label: 'Format version', value: info.format_version }, { label: 'Rows', value: formatNumber(info.num_rows) },
        { label: 'Row groups', value: info.num_row_groups }, { label: 'Columns', value: info.num_columns }, { label: 'Footer size', value: formatBytes(info.serialized_footer_size) },
        { label: 'Page index', value: info.page_index_present ? 'present' : 'absent' },
      ]} />
      <SimpleTable caption="Parquet schema" rows={info.schema} rowKey={(r) => r.name} columns={[
        { key: 'n', header: 'Column', cell: (r) => <span className="font-mono">{r.name}</span> }, { key: 'p', header: 'Physical', cell: (r) => r.physical_type },
        { key: 'l', header: 'Logical', cell: (r) => r.logical_type }, { key: 'c', header: 'Converted', cell: (r) => r.converted_type },
        { key: 'd', header: 'Def', align: 'right', cell: (r) => r.max_definition_level }, { key: 'r', header: 'Rep', align: 'right', cell: (r) => r.max_repetition_level },
        { key: 'f', header: 'Field id', align: 'right', cell: (r) => r.field_id ?? '—' },
      ]} />
      {Object.keys(info.key_value_metadata).length > 0 && <JsonViewer value={info.key_value_metadata} title="Key/value metadata" filename="parquet-kv.json" height={160} />}
    </div>
  )
}

function RowGroups({ info }: { info: ParquetInfo }) {
  const [rg, setRg] = React.useState(0)
  const group = info.row_groups[rg]
  return (
    <div className="space-y-3">
      {info.row_groups_truncated && <p role="status" className="text-xs text-warning">Only the first {info.row_groups.length} row groups are listed.</p>}
      <SimpleTable caption="Row groups" rows={info.row_groups} rowKey={(r) => r.index} onRowClick={(r) => setRg(r.index)} columns={[
        { key: 'i', header: '#', cell: (r) => <span className={r.index === rg ? 'font-bold text-primary' : ''}>{r.index}</span> },
        { key: 'n', header: 'Rows', align: 'right', cell: (r) => formatNumber(r.num_rows) }, { key: 'u', header: 'Uncompressed', align: 'right', cell: (r) => formatBytes(r.total_byte_size) },
        { key: 'c', header: 'Compressed', align: 'right', cell: (r) => formatBytes(r.compressed_size) },
      ]} />
      {group && (
        <>
          <h3 className="text-xs font-semibold">Column chunks · row group {group.index}</h3>
          <SimpleTable caption={`Column chunks of row group ${group.index}`} rows={group.columns} rowKey={(c) => c.column} columns={[
            { key: 'c', header: 'Column', cell: (c) => <span className="font-mono">{c.column}</span> }, { key: 't', header: 'Type', cell: (c) => c.physical_type },
            { key: 'k', header: 'Codec', cell: (c) => c.compression }, { key: 'e', header: 'Encodings', cell: (c) => <span className="flex flex-wrap gap-1">{c.encodings.map((e) => <Badge key={e} variant="outline">{e}</Badge>)}</span> },
            { key: 'v', header: 'Values', align: 'right', cell: (c) => formatNumber(c.num_values) },
            { key: 'cs', header: 'Compressed', align: 'right', cell: (c) => formatBytes(c.total_compressed_size) }, { key: 'us', header: 'Uncompressed', align: 'right', cell: (c) => formatBytes(c.total_uncompressed_size) },
            { key: 'mn', header: 'Min', cell: (c) => <span className="font-mono">{c.statistics ? String(c.statistics.min ?? '—') : '—'}</span> },
            { key: 'mx', header: 'Max', cell: (c) => <span className="font-mono">{c.statistics ? String(c.statistics.max ?? '—') : '—'}</span> },
            { key: 'nc', header: 'Nulls', align: 'right', cell: (c) => c.statistics?.null_count ?? '—' },
            { key: 'dp', header: 'Dict page', cell: (c) => (c.has_dictionary_page ? 'yes' : 'no') },
            { key: 'pi', header: 'Page index', cell: (c) => `${c.has_column_index ? 'col' : '—'}/${c.has_offset_index ? 'off' : '—'}` },
          ]} />
        </>
      )}
    </div>
  )
}

function RowSampler({ tableRef, path, info }: { tableRef: string; path: string; info: ParquetInfo }) {
  const caps = useCapabilities()
  const maxRows = caps.data?.limits.max_row_preview ?? 500
  const names = info.schema.map((c) => c.name)
  const [cols, setCols] = React.useState<string[]>(() => names.slice(0, 6))
  const [filters, setFilters] = React.useState<{ col: string; val: string }[]>([])
  const [limit, setLimit] = React.useState(Math.min(50, maxRows))
  const [offset, setOffset] = React.useState(0)
  const [count, setCount] = React.useState(false)
  const m = useMutation({
    mutationFn: (o: number) => {
      const f: Record<string, unknown> = {}
      for (const x of filters) if (x.col && x.val !== '') f[x.col] = /^-?\d+(\.\d+)?$/.test(x.val) ? Number(x.val) : x.val === 'true' ? true : x.val === 'false' ? false : x.val
      return filesApi.parquetRows(tableRef, path, { columns: cols.length ? cols : undefined, offset: o, limit, filters: f, count })
    },
  })
  const run = (o: number) => { setOffset(o); m.mutate(o) }
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">Bounded sample read directly from the file (max {maxRows} rows per request). Filters are exact-value matches.</p>
      <fieldset className="rounded-md border p-2"><legend className="px-1 text-xs font-medium">Columns</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-1">{names.map((n) => (
          <label key={n} className="flex items-center gap-1.5 text-xs"><Checkbox checked={cols.includes(n)} onCheckedChange={(v) => setCols((c) => (v === true ? [...c, n] : c.filter((x) => x !== n)))} aria-label={`Column ${n}`} />{n}</label>
        ))}</div>
      </fieldset>
      <div className="space-y-1.5">
        {filters.map((f, i) => (
          <div key={i} className="flex items-center gap-2">
            <Select aria-label="Filter column" className="h-8 w-44 text-xs" value={f.col} onChange={(e) => setFilters((x) => x.map((y, j) => (j === i ? { ...y, col: e.target.value } : y)))}>{names.map((n) => <option key={n}>{n}</option>)}</Select>
            <span className="text-xs">=</span>
            <Input aria-label="Filter value" className="h-8 w-48 text-xs" value={f.val} onChange={(e) => setFilters((x) => x.map((y, j) => (j === i ? { ...y, val: e.target.value } : y)))} />
            <Button size="xs" variant="ghost" onClick={() => setFilters((x) => x.filter((_, j) => j !== i))}>Remove</Button>
          </div>
        ))}
        <Button size="sm" variant="outline" onClick={() => setFilters((x) => [...x, { col: names[0], val: '' }])}>Add exact-value filter</Button>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Rows" htmlFor="ps-limit"><Input id="ps-limit" type="number" min={1} max={maxRows} className="w-24" value={limit} onChange={(e) => setLimit(Math.max(1, Math.min(maxRows, Number(e.target.value) || 1)))} /></Field>
        <Field label="Start at row" htmlFor="ps-off"><Input id="ps-off" type="number" min={0} className="w-28" value={offset} onChange={(e) => setOffset(Math.max(0, Number(e.target.value) || 0))} /></Field>
        <label className="flex items-center gap-1.5 pb-2 text-xs"><Checkbox checked={count} onCheckedChange={(v) => setCount(v === true)} aria-label="Count matches" /> Count matching rows</label>
        <Button onClick={() => run(offset)} loading={m.isPending}>Read rows</Button>
      </div>
      {m.isError && <ErrorPanel error={m.error} />}
      {m.data && (
        <div className="space-y-2">
          <p className="text-xs text-muted-foreground">
            Returned {m.data.returned} row(s) · scanned {formatNumber(m.data.rows_scanned)} · row groups skipped by statistics: {m.data.row_groups_skipped_by_statistics}
            {m.data.scan_truncated && ' · scan truncated'}
            {m.data.matching_rows != null && ` · matching rows: ${formatNumber(m.data.matching_rows)}`}
            {m.data.matching_rows == null && m.data.matching_rows_lower_bound != null && ` · at least ${formatNumber(m.data.matching_rows_lower_bound)} matching rows`}
          </p>
          <SimpleTable caption="Sampled rows" dense rows={m.data.rows} rowKey={(_, i) => i} columns={m.data.columns.map((c) => ({ key: c, header: c, cell: (r: Record<string, unknown>) => <span className="font-mono">{r[c] === null || r[c] === undefined ? '∅' : typeof r[c] === 'object' ? JSON.stringify(r[c]) : String(r[c])}</span> }))} />
          <div className="flex gap-2">
            <Button size="sm" variant="outline" disabled={offset <= 0 || m.isPending} onClick={() => run(Math.max(0, offset - limit))}>Previous rows</Button>
            <Button size="sm" variant="outline" disabled={m.data.returned < limit || m.isPending} onClick={() => run(offset + limit)}>Next rows</Button>
          </div>
        </div>
      )}
    </div>
  )
}

export function ParquetInspector({ tableRef, path }: { tableRef: string; path: string }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'parquet', path], queryFn: () => filesApi.parquet(tableRef, path) })
  return (
    <QueryBoundary query={q} rows={6}>
      {(info) => (
        <Tabs defaultValue="footer">
          <TabsList><TabsTrigger value="footer">Footer & schema</TabsTrigger><TabsTrigger value="groups">Row groups & chunks</TabsTrigger><TabsTrigger value="rows">Row sample</TabsTrigger></TabsList>
          <TabsContent value="footer"><ParquetFooter info={info} /></TabsContent>
          <TabsContent value="groups"><RowGroups info={info} /></TabsContent>
          <TabsContent value="rows"><RowSampler tableRef={tableRef} path={path} info={info} /></TabsContent>
        </Tabs>
      )}
    </QueryBoundary>
  )
}

export function PuffinInspector({ tableRef, path }: { tableRef: string; path: string }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'puffin', path], queryFn: () => filesApi.puffin(tableRef, path) })
  return (
    <QueryBoundary query={q}>
      {(p: PuffinInfo) => (
        <div className="space-y-4">
          <KeyValue items={[{ label: 'Size', value: formatBytes(p.size) }, { label: 'Magic', value: p.header_magic }, { label: 'Footer payload', value: formatBytes(p.footer_payload_size) }, { label: 'Flags', value: JSON.stringify(p.flags) }, { label: 'Blobs', value: p.blob_count }]} />
          <SimpleTable caption="Puffin blobs" rows={p.blobs} rowKey={(_, i) => i} columns={[
            { key: 't', header: 'Type', cell: (b) => <span className="font-mono">{b.type}</span> }, { key: 'f', header: 'Fields', cell: (b) => b.fields.join(', ') },
            { key: 's', header: 'Snapshot', cell: (b) => b.snapshot_id ?? '—' }, { key: 'q', header: 'Seq', align: 'right', cell: (b) => b.sequence_number ?? '—' },
            { key: 'o', header: 'Offset', align: 'right', cell: (b) => formatNumber(b.offset) }, { key: 'l', header: 'Length', align: 'right', cell: (b) => formatBytes(b.length) },
            { key: 'c', header: 'Codec', cell: (b) => b.compression_codec ?? 'none' }, { key: 'p', header: 'Properties', cell: (b) => <span className="font-mono">{JSON.stringify(b.properties)}</span> },
          ]} />
          {Object.keys(p.properties).length > 0 && <JsonViewer value={p.properties} title="Puffin properties" height={120} />}
        </div>
      )}
    </QueryBoundary>
  )
}

/** Bitmap strip of deleted row positions (compressed to ranges) over the data file's row span. */
export function RangesBar({ ranges, total }: { ranges: [number, number][]; total: number }) {
  const span = Math.max(1, total)
  return (
    <div>
      <svg role="img" aria-label={`Deleted row ranges over ${formatNumber(span)} rows`} viewBox="0 0 1000 24" preserveAspectRatio="none" className="h-6 w-full rounded border bg-muted">
        {ranges.map(([a, b], i) => <rect key={i} x={(a / span) * 1000} width={Math.max(1.5, ((b - a + 1) / span) * 1000)} y={0} height={24} className="fill-destructive" />)}
      </svg>
      <div className="mt-0.5 flex justify-between text-[10px] text-muted-foreground"><span>row 0</span><span>row {formatNumber(span - 1)}</span></div>
    </div>
  )
}

export function DeleteInspector({ tableRef, path }: { tableRef: string; path: string }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'delete', path], queryFn: () => filesApi.deleteFile(tableRef, path) })
  return (
    <QueryBoundary query={q}>
      {(d: DeleteInspect) => {
        if (d.kind === 'position_deletes') {
          return (
            <div className="space-y-3">
              <KeyValue items={[{ label: 'Kind', value: 'Position deletes' }, { label: 'Rows', value: formatNumber(d.total_rows) }, { label: 'Rows scanned', value: `${formatNumber(d.rows_scanned)}${d.scan_truncated ? ' (truncated)' : ''}` }, { label: 'Referenced data files', value: d.referenced_data_files }]} />
              <SimpleTable caption="Deletes per data file" rows={d.deletes_per_data_file} rowKey={(r) => r.file_path} columns={[{ key: 'f', header: 'Data file', cell: (r) => <span className="font-mono" title={r.file_path}>{basename(r.file_path)}</span> }, { key: 'n', header: 'Deleted rows', align: 'right', cell: (r) => formatNumber(r.deleted_rows) }]} />
              <h3 className="text-xs font-semibold">Sample positions</h3>
              <SimpleTable caption="Sample deleted positions" dense rows={d.sample} rowKey={(_, i) => i} columns={[{ key: 'f', header: 'Data file', cell: (r) => <span className="font-mono">{basename(r.file_path)}</span> }, { key: 'p', header: 'Position', align: 'right', cell: (r) => r.pos }]} />
            </div>
          )
        }
        if (d.kind === 'equality_deletes') {
          return (
            <div className="space-y-3">
              <KeyValue items={[{ label: 'Kind', value: 'Equality deletes' }, { label: 'Rows', value: formatNumber(d.total_rows) }, { label: 'Equality field ids', value: d.equality_ids.join(', ') || '—' }]} />
              <SimpleTable caption="Equality columns" rows={d.columns} rowKey={(c) => c.name} columns={[{ key: 'n', header: 'Column', cell: (c) => <span className="font-mono">{c.name}</span> }, { key: 't', header: 'Type', cell: (c) => c.type }, { key: 'i', header: 'Field id', align: 'right', cell: (c) => c.field_id ?? '—' }]} />
              <h3 className="text-xs font-semibold">Sample rows</h3>
              <SimpleTable caption="Sample equality delete rows" dense rows={d.sample} rowKey={(_, i) => i} columns={d.columns.map((c) => ({ key: c.name, header: c.name, cell: (r: Record<string, unknown>) => <span className="font-mono">{String(r[c.name] ?? '∅')}</span> }))} />
            </div>
          )
        }
        const total = d.data_file_records ?? (d.max_position != null ? d.max_position + 1 : 0)
        return (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="info">Deletion vector</Badge>
              {d.crc32_valid === true && <Badge variant="success">CRC valid</Badge>}
              {d.crc32_valid === false && <Badge variant="destructive">CRC mismatch</Badge>}
              {(d.crc32_valid === null || d.crc32_valid === undefined) && <Badge variant="muted">CRC not checked</Badge>}
            </div>
            <KeyValue items={[
              { label: 'Encoding', value: d.encoding }, { label: 'Referenced data file', value: d.referenced_data_file ?? '—' }, { label: 'Puffin file', value: d.puffin_path },
              { label: 'Blob offset / length', value: `${formatNumber(d.offset)} / ${formatNumber(d.length)}` }, { label: 'Cardinality', value: formatNumber(d.cardinality) },
              { label: 'Max position', value: d.max_position ?? '—' }, { label: 'Deleted fraction', value: formatPercent(d.deleted_fraction) },
              ...(d.crc32_expected != null ? [{ label: 'CRC expected / actual', value: `${d.crc32_expected} / ${d.crc32_actual}` }] : []),
            ]} />
            {d.problems.length > 0 && <ul role="alert" className="rounded border border-destructive/40 bg-destructive/10 p-2 text-xs">{d.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
            {total > 0 && <RangesBar ranges={d.ranges} total={total} />}
            {d.ranges_truncated && <p className="text-xs text-warning">Range list truncated; cardinality counts all deleted rows.</p>}
            <SimpleTable caption="Deleted ranges" dense rows={d.ranges.slice(0, 200)} rowKey={(_, i) => i} columns={[{ key: 'a', header: 'From', align: 'right', cell: (r) => formatNumber(r[0]) }, { key: 'b', header: 'To', align: 'right', cell: (r) => formatNumber(r[1]) }, { key: 'n', header: 'Rows', align: 'right', cell: (r) => formatNumber(r[1] - r[0] + 1) }]} />
          </div>
        )
      }}
    </QueryBoundary>
  )
}

export function FileInspectorDrawer({ tableRef, file, onClose, initial }: { tableRef: string; file: Pick<FileRef, 'path' | 'file_type'> | null; onClose: () => void; initial?: InspectorKind }) {
  const canDownload = usePermission('downloads:files')
  const kind = file ? (initial ?? inspectorFor(file)) : null
  return (
    <Dialog open={!!file} onOpenChange={(o) => !o && onClose()}>
      <DialogContent side="right" className="w-[min(98vw,980px)]">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 pr-6"><span className="truncate font-mono text-sm" title={file?.path}>{file ? basename(file.path) : ''}</span>{file && <CopyButton text={file.path} label="Copy path" />}</DialogTitle>
          <DialogDescription className="break-all">{file?.path}</DialogDescription>
          {file && canDownload && <div className="pt-1"><Button asChild size="sm" variant="outline"><a href={filesApi.downloadUrl(tableRef, file.path)} download><Download className="h-3.5 w-3.5" /> Download file</a></Button></div>}
        </DialogHeader>
        <DialogBody>
          {file && kind === 'parquet' && <ParquetInspector tableRef={tableRef} path={file.path} />}
          {file && kind === 'puffin' && <PuffinInspector tableRef={tableRef} path={file.path} />}
          {file && kind === 'delete' && <DeleteInspector tableRef={tableRef} path={file.path} />}
          {file && !kind && <p className="text-sm text-muted-foreground">No inspector is available for this file type. Supported: Parquet, Puffin and delete files.</p>}
        </DialogBody>
      </DialogContent>
    </Dialog>
  )
}
