import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { deltaApi } from '@/api'
import type { DeltaFile, DeltaVersion } from '@/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/input'
import { KeyValue, Section } from '@/components/common/blocks'
import { QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { JsonViewer } from '@/components/json/JsonViewer'
import { formatBytes, formatNumber, formatTs } from '@/lib/utils'
import { useSelectedSnapshot } from '@/stores'
import { ChangeTable } from './OverviewSchemaTabs'
import { shortFile } from './shared'

const PAGE = 25

function FileList({ title, files, total }: { title: string; files: DeltaFile[]; total: number }) {
  return (
    <Section title={`${title} (${formatNumber(total)})`} description={total > files.length ? `Showing the first ${files.length}.` : undefined}>
      <SimpleTable caption={title} dense rows={files} rowKey={(f) => f.path} empty="None."
        columns={[
          { key: 'p', header: 'File', cell: (f) => <span className="font-mono" title={f.path}>{shortFile(f.path)}</span> },
          { key: 's', header: 'Size', align: 'right', cell: (f) => formatBytes(f.size_bytes) },
          { key: 'r', header: 'Rows', align: 'right', cell: (f) => (f.num_records == null ? '—' : formatNumber(f.num_records)) },
          { key: 'd', header: 'Deletion vector', cell: (f) => (f.has_deletion_vector ? <Badge variant="warning">{f.deleted_rows} rows</Badge> : '') },
        ]} />
    </Section>
  )
}

function VersionDetail({ tableRef, version, onUse, isSelected }: { tableRef: string; version: string; onUse: () => void; isSelected: boolean }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'version', version], queryFn: () => deltaApi.version(tableRef, version) })
  return (
    <QueryBoundary query={q} rows={5}>
      {(d) => {
        const ci = d.commit_info
        const pick = (k: string) => (ci[k] == null ? undefined : String(ci[k]))
        const params = Object.entries(d.version.summary).filter(([k]) => k.startsWith('param.')).map(([k, v]) => ({ label: k.slice(6), value: v }))
        const metrics = Object.entries(d.version.summary).filter(([k]) => k.startsWith('metric.')).map(([k, v]) => ({ label: k.slice(7), value: v }))
        return (
          <div className="space-y-4" data-testid="delta-version-detail">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold">Version {version}</h3>
              <Badge variant="outline">{d.version.operation ?? 'unknown operation'}</Badge>
              {d.is_checkpoint && <Badge variant="info">checkpoint baseline</Badge>}
              <Button size="sm" variant="outline" className="ml-auto" onClick={onUse} disabled={isSelected}>{isSelected ? 'Selected for other tabs' : 'Use this version in other tabs'}</Button>
            </div>
            {d.is_checkpoint && <p className="text-xs text-muted-foreground">This version was reconstructed from a checkpoint, so its individual file changes are not available.</p>}
            <div className="grid gap-4 xl:grid-cols-2">
              <Section title="Commit information">
                <KeyValue items={[
                  { label: 'Time', value: formatTs(d.version.timestamp_ms) },
                  { label: 'Engine', value: pick('engineInfo') ?? '—' }, { label: 'User', value: pick('userName') ?? pick('userId') ?? '—' },
                  { label: 'Read version', value: pick('readVersion') ?? '—' }, { label: 'Isolation level', value: pick('isolationLevel') ?? '—' },
                  { label: 'Blind append', value: pick('isBlindAppend') ?? '—' }, { label: 'Actions', value: Object.entries(d.action_counts).map(([k, n]) => `${n} ${k}`).join(', ') || '—' },
                ]} />
              </Section>
              <Section title="Operation parameters and metrics">
                {params.length + metrics.length === 0 ? <p className="text-sm text-muted-foreground">No parameters or metrics were recorded.</p> : <KeyValue items={[...params, ...metrics]} mono />}
              </Section>
            </div>
            <div className="grid gap-4 xl:grid-cols-2">
              <FileList title="Files added" files={d.added_files} total={d.added_total} />
              <FileList title="Files removed" files={d.removed_files} total={d.removed_total} />
            </div>
            {d.schema_changes.length > 0 && <Section title="Schema changes"><ChangeTable changes={d.schema_changes} /></Section>}
            {Object.keys(d.configuration_changes).length > 0 && (
              <Section title="Configuration changes">
                <SimpleTable caption="Configuration changes" dense rows={Object.entries(d.configuration_changes)} rowKey={([k]) => k}
                  columns={[{ key: 'k', header: 'Property', cell: ([k]) => <span className="font-mono">{k}</span> }, { key: 'o', header: 'Before', cell: ([, c]) => c.old ?? '—' }, { key: 'n', header: 'After', cell: ([, c]) => c.new ?? '—' }]} />
              </Section>
            )}
            <JsonViewer value={d.raw_actions as never} title={`Raw actions${d.raw_actions_truncated ? ' (first entries)' : ''}`} filename={`delta-version-${version}.json`} height={280} />
          </div>
        )
      }}
    </QueryBoundary>
  )
}

function Flags({ v }: { v: DeltaVersion }) {
  return (
    <span className="flex flex-wrap gap-1">
      {v.is_current && <Badge variant="success">current</Badge>}
      {v.is_checkpoint && <Badge variant="info">checkpoint</Badge>}
      {v.summary.schema_changed && <Badge variant="warning">schema</Badge>}
      {v.summary.protocol_changed && <Badge variant="warning">protocol</Badge>}
    </span>
  )
}

export function HistoryTab({ tableRef }: { tableRef: string }) {
  const [offset, setOffset] = React.useState(0)
  const [operation, setOperation] = React.useState('')
  const [open, setOpen] = React.useState<string | null>(null)
  const [selected, setSelected] = useSelectedSnapshot(tableRef)
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'history', offset, operation], queryFn: () => deltaApi.versions(tableRef, offset, PAGE, operation || undefined), placeholderData: (p) => p })
  const ops = useQuery({ queryKey: ['table', tableRef, 'delta', 'versions', 'options'], queryFn: () => deltaApi.versions(tableRef, 0, 200) })
  const operations = [...new Set((ops.data?.items ?? []).map((v) => v.operation).filter((o): o is string => !!o))].sort()
  return (
    <div className="space-y-4">
      <Section title="Commit history" description="Newest first. Select a row to see what the commit changed.">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <Select aria-label="Filter by operation" className="h-8 w-52 text-xs" value={operation} onChange={(e) => { setOperation(e.target.value); setOffset(0) }}>
            <option value="">All operations</option>
            {operations.map((o) => <option key={o}>{o}</option>)}
          </Select>
        </div>
        <QueryBoundary query={q} rows={6}>
          {(page) => (
            <>
              <SimpleTable caption="Delta commit history" rows={page.items} rowKey={(v) => v.version_id} onRowClick={(v) => setOpen(v.version_id)} empty="No versions match."
                columns={[
                  { key: 'v', header: 'Version', cell: (v) => <span className={v.version_id === open ? 'font-semibold text-primary' : 'font-mono'}>{v.version_id}</span> },
                  { key: 't', header: 'Time', cell: (v) => formatTs(v.timestamp_ms) },
                  { key: 'o', header: 'Operation', cell: (v) => v.operation ?? '—' },
                  { key: 'a', header: 'Files +/−', align: 'right', cell: (v) => (v.added_files == null ? '—' : `+${v.added_files} / −${v.removed_files ?? 0}`) },
                  { key: 'ar', header: 'Rows added', align: 'right', cell: (v) => (v.added_records == null ? '—' : formatNumber(v.added_records)) },
                  { key: 'tf', header: 'Total files', align: 'right', cell: (v) => formatNumber(v.total_data_files) },
                  { key: 'tr', header: 'Total rows', align: 'right', cell: (v) => (v.total_records == null ? '—' : formatNumber(v.total_records)) },
                  { key: 'tb', header: 'Size', align: 'right', cell: (v) => formatBytes(v.total_bytes) },
                  { key: 'f', header: '', cell: (v) => <Flags v={v} /> },
                ]} />
              <div className="mt-2 flex items-center justify-between text-xs text-muted-foreground">
                <span>{formatNumber(page.total)} versions</span>
                <span className="flex gap-2">
                  <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Newer</Button>
                  <Button size="sm" variant="outline" disabled={offset + PAGE >= page.total} onClick={() => setOffset(offset + PAGE)}>Older</Button>
                </span>
              </div>
            </>
          )}
        </QueryBoundary>
      </Section>
      {open != null && <VersionDetail tableRef={tableRef} version={open} isSelected={selected === open} onUse={() => setSelected(open)} />}
    </div>
  )
}
