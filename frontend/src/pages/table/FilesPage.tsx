import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { Download, FolderSearch, History, Microscope, Save, Trash2 } from 'lucide-react'
import { filesApi } from '@/api'
import type { FileGroup, FileGroupsPage, FilesPage, FileRef } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Checkbox } from '@/components/ui/tabs'
import { Field, Input, Select } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { CopyLinkButton, PageHeader, Section } from '@/components/common/blocks'
import { EntryStatusBadge, FileTypeBadge } from '@/components/common/badges'
import { DataTable, type Col } from '@/components/common/DataTable'
import { ErrorPanel } from '@/components/common/feedback'
import { Pager } from '@/components/common/Pager'
import { FileHistoryDrawer } from '@/features/files/HistoryDrawer'
import { FileInspectorDrawer, inspectorFor } from '@/features/files/Inspectors'
import {
  CONTENT_TYPES, ENTRY_STATUSES, GROUP_BYS, activeFilterCount, filtersFromParams, filtersToParams, filtersToPayload, filtersToQuery, payloadToFilters, type FileFilters,
} from '@/features/files/filters'
import { flattenFields } from '@/features/metadata/NodeDetails'
import { useTableOverview, useTableRef } from '@/hooks/useTable'
import { toastApiError } from '@/lib/errors'
import { basename, formatBytes, formatNumber, partitionLabel } from '@/lib/utils'
import { notify, useSelectionStore, useUiStore, usePermission } from '@/stores'

const GROUP_FILTER_KEY: Record<string, keyof FileFilters> = { partition: 'partition', manifest: 'manifest', format: 'file_format', snapshot: 'added_in_snapshot' }

function FilterPanel({ value, onApply, columns }: { value: FileFilters; onApply: (f: FileFilters) => void; columns: string[] }) {
  const [d, setD] = React.useState(value)
  React.useEffect(() => setD(value), [value])
  const set = <K extends keyof FileFilters>(k: K, v: FileFilters[K]) => setD((s) => ({ ...s, [k]: v }))
  const toggle = (k: 'content_type' | 'status', v: string) => set(k, d[k].includes(v) ? d[k].filter((x) => x !== v) : [...d[k], v])
  return (
    <form aria-label="File filters" className="space-y-3" onSubmit={(e) => { e.preventDefault(); onApply({ ...d, offset: 0 }) }}>
      <div className="grid gap-3 md:grid-cols-3 xl:grid-cols-4">
        <Field label="Path contains" htmlFor="f-path"><Input id="f-path" value={d.path} onChange={(e) => set('path', e.target.value)} placeholder="region=EU" /></Field>
        <Field label="Partition contains" htmlFor="f-part"><Input id="f-part" value={d.partition} onChange={(e) => set('partition', e.target.value)} placeholder="region=EU" /></Field>
        <Field label="Manifest" htmlFor="f-man"><Input id="f-man" value={d.manifest} onChange={(e) => set('manifest', e.target.value)} placeholder="manifest path" /></Field>
        <Field label="File format" htmlFor="f-fmt"><Select id="f-fmt" value={d.file_format} onChange={(e) => set('file_format', e.target.value)}><option value="">Any</option><option>PARQUET</option><option>AVRO</option><option>ORC</option><option>PUFFIN</option></Select></Field>
        <Field label="Added in snapshot" htmlFor="f-add"><Input id="f-add" value={d.added_in_snapshot} onChange={(e) => set('added_in_snapshot', e.target.value)} /></Field>
        <Field label="Min size (bytes)" htmlFor="f-min"><Input id="f-min" type="number" min={0} value={d.min_size} onChange={(e) => set('min_size', e.target.value)} /></Field>
        <Field label="Max size (bytes)" htmlFor="f-max"><Input id="f-max" type="number" min={0} value={d.max_size} onChange={(e) => set('max_size', e.target.value)} /></Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Bounds column" htmlFor="f-bc"><Select id="f-bc" value={d.bounds_column} onChange={(e) => set('bounds_column', e.target.value)}><option value="">—</option>{columns.map((c) => <option key={c}>{c}</option>)}</Select></Field>
          <Field label="Value within bounds" htmlFor="f-bv"><Input id="f-bv" value={d.bounds_value} disabled={!d.bounds_column} onChange={(e) => set('bounds_value', e.target.value)} /></Field>
        </div>
      </div>
      <div className="flex flex-wrap gap-x-8 gap-y-2">
        <fieldset><legend className="mb-1 text-xs font-medium text-muted-foreground">Content type</legend><div className="flex flex-wrap gap-3">{CONTENT_TYPES.map((c) => <label key={c} className="flex items-center gap-1.5 text-xs"><Checkbox checked={d.content_type.includes(c)} onCheckedChange={() => toggle('content_type', c)} aria-label={`Content ${c}`} />{c.replace('_', ' ')}</label>)}</div></fieldset>
        <fieldset><legend className="mb-1 text-xs font-medium text-muted-foreground">Entry status (default: live files)</legend><div className="flex gap-3">{ENTRY_STATUSES.map((c) => <label key={c} className="flex items-center gap-1.5 text-xs"><Checkbox checked={d.status.includes(c)} onCheckedChange={() => toggle('status', c)} aria-label={`Status ${c}`} />{c}</label>)}</div></fieldset>
      </div>
      <div className="flex flex-wrap gap-2"><Button type="submit">Apply filters</Button><Button type="button" variant="ghost" onClick={() => onApply({ ...value, manifest: '', content_type: [], status: [], path: '', partition: '', file_format: '', added_in_snapshot: '', min_size: '', max_size: '', bounds_column: '', bounds_value: '', offset: 0 })}>Clear filters</Button></div>
    </form>
  )
}

function SavedFilters({ tableRef, current, onApply }: { tableRef: string; current: FileFilters; onApply: (f: FileFilters) => void }) {
  const qc = useQueryClient()
  const scope = 'files'
  const list = useQuery({ queryKey: ['saved-filters', scope], queryFn: () => filesApi.savedFilters(scope) })
  const [open, setOpen] = React.useState(false)
  const [name, setName] = React.useState('')
  const save = useMutation({
    mutationFn: () => filesApi.saveFilter(scope, name.trim(), filtersToPayload(current)),
    onSuccess: async () => { await qc.invalidateQueries({ queryKey: ['saved-filters', scope] }); notify.success('Filter saved'); setOpen(false); setName('') },
    onError: (e) => toastApiError(e, 'Could not save filter'),
  })
  const remove = useMutation({
    mutationFn: (id: number) => filesApi.deleteSavedFilter(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['saved-filters', scope] }),
    onError: (e) => toastApiError(e, 'Could not delete filter'),
  })
  void tableRef
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Select aria-label="Saved filters" className="h-8 w-48 text-xs" value="" onChange={(e) => { const f = list.data?.items.find((x) => String(x.id) === e.target.value); if (f) onApply(payloadToFilters(f.payload)) }}>
        <option value="">Saved filters…</option>{list.data?.items.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
      </Select>
      <Button size="sm" variant="outline" onClick={() => setOpen(true)}><Save className="h-3.5 w-3.5" /> Save current</Button>
      {(list.data?.items.length ?? 0) > 0 && (
        <details className="text-xs"><summary className="cursor-pointer text-muted-foreground">Manage</summary>
          <ul className="mt-1 space-y-1">{list.data!.items.map((f) => <li key={f.id} className="flex items-center gap-2">{f.name}<Button size="icon-sm" variant="ghost" aria-label={`Delete saved filter ${f.name}`} onClick={() => remove.mutate(f.id)}><Trash2 className="h-3 w-3" /></Button></li>)}</ul>
        </details>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-sm"><DialogHeader><DialogTitle>Save filter</DialogTitle><DialogDescription>Saved filters are private to you.</DialogDescription></DialogHeader>
          <form onSubmit={(e) => { e.preventDefault(); if (name.trim()) save.mutate() }}>
            <DialogBody><Field label="Name" htmlFor="sf-name"><Input id="sf-name" autoFocus value={name} onChange={(e) => setName(e.target.value)} /></Field></DialogBody>
            <DialogFooter><Button type="button" variant="outline" onClick={() => setOpen(false)}>Cancel</Button><Button type="submit" loading={save.isPending} disabled={!name.trim()}>Save</Button></DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  )
}

export default function FilesPage() {
  const ref = useTableRef()
  const [sp, setSp] = useSearchParams()
  const overview = useTableOverview(ref)
  const selected = useSelectionStore((s) => s.snapshotByTable[ref] ?? null)
  const canDownload = usePermission('downloads:files')
  const { filesColumnVisibility, filesColumnOrder, setFilesColumns } = useUiStore()
  const filters = React.useMemo(() => filtersFromParams(sp), [sp])
  const snapshotId = filters.snapshot_id || selected || undefined
  const apply = React.useCallback((f: FileFilters) => setSp(filtersToParams(f), { replace: false }), [setSp])
  const query = React.useMemo(() => filtersToQuery(filters, snapshotId), [filters, snapshotId])
  const grouped = !!filters.group_by
  const list = useQuery<FilesPage | FileGroupsPage>({ queryKey: ['table', ref, 'files', query], queryFn: () => (grouped ? filesApi.groups(ref, query) : filesApi.list(ref, query)), placeholderData: (p) => p })
  const [inspect, setInspect] = React.useState<FileRef | null>(null)
  const [history, setHistory] = React.useState<string | null>(null)
  const [showFilters, setShowFilters] = React.useState(false)
  const schema = overview.data?.table.schemas.find((s) => s.schema_id === overview.data?.table.current_schema_id)
  const columnNames = React.useMemo(() => (schema ? flattenFields(schema.fields).map((x) => x.path) : []), [schema])
  const nActive = activeFilterCount(filters)

  const fileCols = React.useMemo<Col<FileRef>[]>(() => [
    { id: 'status', header: 'Status', sortKey: 'status', cell: (c) => <EntryStatusBadge status={c.row.original.status} /> },
    { id: 'type', header: 'Type', sortKey: 'type', cell: (c) => <FileTypeBadge type={c.row.original.file_type} /> },
    { id: 'path', header: 'Path', sortKey: 'path', cell: (c) => <span className="font-mono" title={c.row.original.path}>{basename(c.row.original.path)}</span>, label: 'Path' },
    { id: 'partition', header: 'Partition', sortKey: 'partition', cell: (c) => <span className="font-mono">{partitionLabel(c.row.original.partition)}</span> },
    { id: 'format', header: 'Format', sortKey: 'format', cell: (c) => c.row.original.file_format ?? '—' },
    { id: 'records', header: 'Records', sortKey: 'records', className: 'text-right', cell: (c) => formatNumber(c.row.original.record_count) },
    { id: 'size', header: 'Size', sortKey: 'size', className: 'text-right', cell: (c) => formatBytes(c.row.original.size_bytes) },
    { id: 'snapshot', header: 'Added in', sortKey: 'snapshot', cell: (c) => <span className="font-mono">{c.row.original.snapshot_id ?? '—'}</span> },
    { id: 'manifest', header: 'Manifest', sortKey: 'manifest', cell: (c) => <span className="font-mono" title={c.row.original.manifest_path ?? ''}>{c.row.original.manifest_path ? basename(c.row.original.manifest_path) : '—'}</span> },
    { id: 'seq', header: 'Seq', sortKey: 'seq', className: 'text-right', cell: (c) => c.row.original.sequence_number ?? '—' },
    { id: 'spec', header: 'Spec', className: 'text-right', cell: (c) => c.row.original.partition_spec_id ?? '—' },
    {
      id: 'actions', header: 'Actions', label: 'Actions', cell: (c) => {
        const f = c.row.original
        return (
          <span className="flex gap-0.5" onClick={(e) => e.stopPropagation()}>
            {inspectorFor(f) && <Button size="icon-sm" variant="ghost" aria-label={`Inspect ${basename(f.path)}`} title="Inspect file" onClick={() => setInspect(f)}><Microscope className="h-3.5 w-3.5" /></Button>}
            <Button size="icon-sm" variant="ghost" aria-label={`History of ${basename(f.path)}`} title="File history & lineage" onClick={() => setHistory(f.path)}><History className="h-3.5 w-3.5" /></Button>
            <Button size="icon-sm" variant="ghost" aria-label={`Show ${basename(f.path)} in storage tree`} title="Show in storage tree" asChild><Link to={`/t/${encodeURIComponent(ref)}/storage?path=${encodeURIComponent(f.path)}`}><FolderSearch className="h-3.5 w-3.5" /></Link></Button>
            {canDownload && <Button size="icon-sm" variant="ghost" aria-label={`Download ${basename(f.path)}`} title="Download" asChild><a href={filesApi.downloadUrl(ref, f.path)} download><Download className="h-3.5 w-3.5" /></a></Button>}
          </span>
        )
      },
    },
  ], [ref, canDownload])

  const groupCols: Col<FileGroup>[] = [
    { id: 'grp', header: GROUP_BYS.includes(filters.group_by as (typeof GROUP_BYS)[number]) ? filters.group_by : 'Group', sortKey: 'key', cell: (c) => <span className="font-mono">{c.row.original.grp ?? '∅'}</span> },
    { id: 'files', header: 'Files', sortKey: 'files', className: 'text-right', cell: (c) => formatNumber(c.row.original.files) },
    { id: 'records', header: 'Records', sortKey: 'records', className: 'text-right', cell: (c) => formatNumber(c.row.original.records) },
    { id: 'bytes', header: 'Total size', sortKey: 'bytes', className: 'text-right', cell: (c) => formatBytes(c.row.original.bytes) },
    { id: 'avg', header: 'Avg size', sortKey: 'avg', className: 'text-right', cell: (c) => formatBytes(c.row.original.avg_size) },
    { id: 'min', header: 'Min', className: 'text-right', cell: (c) => formatBytes(c.row.original.min_size) },
    { id: 'max', header: 'Max', className: 'text-right', cell: (c) => formatBytes(c.row.original.max_size) },
  ]
  const onGroupClick = (g: FileGroup) => {
    const key = GROUP_FILTER_KEY[filters.group_by]
    if (!key || g.grp == null) return
    apply({ ...filters, [key]: String(g.grp), group_by: '', offset: 0 })
  }
  const sortKey = filters.sort === 'path' && grouped ? 'key' : filters.sort

  return (
    <div className="space-y-3 p-4">
      <PageHeader title="Files" description={`Manifest entries for snapshot ${snapshotId ?? 'current'}. Filtering, sorting and paging run on the server; rows are virtualized.`}
        actions={<>
          <CopyLinkButton label="Copy filtered view link" />
          {canDownload && <Button asChild variant="outline" size="sm"><a href={filesApi.csvUrl(ref, snapshotId)} download><Download className="h-3.5 w-3.5" /> Export CSV</a></Button>}
        </>} />
      <Section title={<span className="flex items-center gap-2">Filters {nActive > 0 && <Badge variant="info">{nActive} active</Badge>}</span>} actions={<Button size="sm" variant="ghost" aria-expanded={showFilters} onClick={() => setShowFilters((v) => !v)}>{showFilters ? 'Hide' : 'Show'}</Button>}>
        {showFilters && <FilterPanel value={filters} onApply={apply} columns={columnNames} />}
        <div className={showFilters ? 'mt-3 border-t pt-3' : ''}>
          <div className="flex flex-wrap items-center gap-3">
            <Field label="Group by" htmlFor="f-group" className="w-44"><Select id="f-group" value={filters.group_by} onChange={(e) => apply({ ...filters, group_by: e.target.value, sort: e.target.value ? 'key' : 'path', desc: false, offset: 0 })}><option value="">No grouping (list files)</option>{GROUP_BYS.map((g) => <option key={g} value={g}>{g}</option>)}</Select></Field>
            <div className="mt-4"><SavedFilters tableRef={ref} current={filters} onApply={apply} /></div>
          </div>
        </div>
      </Section>
      {list.isError && <ErrorPanel error={list.error} onRetry={() => void list.refetch()} />}
      {grouped ? (
        <DataTable<FileGroup> caption="File groups" columns={groupCols} data={(list.data?.items as FileGroup[] | undefined) ?? []} loading={list.isPending} height={440} sort={{ key: sortKey, desc: filters.desc }}
          onSortChange={(k, d) => apply({ ...filters, sort: k, desc: d, offset: 0 })} onRowClick={onGroupClick} empty="No groups." />
      ) : (
        <DataTable<FileRef> caption="Files" columns={fileCols} data={(list.data?.items as FileRef[] | undefined) ?? []} loading={list.isPending} height={520} columnChooser
          getRowId={(r, i) => `${r.path}:${r.manifest_path}:${i}`}
          sort={{ key: filters.sort, desc: filters.desc }} onSortChange={(k, d) => apply({ ...filters, sort: k, desc: d, offset: 0 })}
          columnVisibility={filesColumnVisibility} onColumnVisibilityChange={(v) => setFilesColumns({ visibility: v })}
          columnOrder={filesColumnOrder} onColumnOrderChange={(o) => setFilesColumns({ order: o })} empty="No files match these filters." />
      )}
      {list.data && <Pager offset={filters.offset} limit={filters.limit} total={list.data.total} loading={list.isFetching} onChange={(o) => apply({ ...filters, offset: o })} onLimitChange={(l) => apply({ ...filters, limit: l, offset: 0 })} limits={[50, 100, 200, 500]} />}
      <FileInspectorDrawer tableRef={ref} file={inspect} onClose={() => setInspect(null)} />
      <FileHistoryDrawer tableRef={ref} path={history} onClose={() => setHistory(null)} />
    </div>
  )
}
