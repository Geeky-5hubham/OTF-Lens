import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { deltaApi } from '@/api'
import type { DeltaLogFile, DeltaLogFileContent } from '@/api'
import { Badge } from '@/components/ui/badge'
import { Input, Select } from '@/components/ui/input'
import { CopyButton, KeyValue, Section, StatCard } from '@/components/common/blocks'
import { QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { JsonViewer } from '@/components/json/JsonViewer'
import { formatBytes, formatNumber, formatTs } from '@/lib/utils'

const STATE_VARIANT: Record<string, 'success' | 'info' | 'outline' | 'warning' | 'destructive'> = {
  replayed: 'success', baseline: 'info', available: 'outline', older: 'outline', 'not read': 'warning', unsupported: 'destructive', informational: 'outline',
}
const KIND_FILTERS = [
  { v: '', l: 'All log files' }, { v: 'commit', l: 'JSON commits' }, { v: 'checkpoint', l: 'Checkpoints' }, { v: 'last_checkpoint', l: '_last_checkpoint' },
  { v: 'crc', l: 'Checksums (.crc)' }, { v: 'compacted', l: 'Compacted logs' }, { v: 'other', l: 'Other / sidecars' },
]
const matchesKind = (f: DeltaLogFile, kind: string) => !kind || f.kind === kind || (kind === 'other' && !['commit', 'checkpoint', 'last_checkpoint', 'crc', 'compacted'].includes(f.kind))

function versionLabel(f: DeltaLogFile): string {
  if (f.version == null) return '—'
  if (f.end_version != null) return `${f.version}–${f.end_version}`
  return f.parts && f.parts > 1 ? `${f.version} (part ${f.part}/${f.parts})` : String(f.version)
}

function Content({ c }: { c: DeltaLogFileContent }) {
  return (
    <div className="space-y-3" data-testid="delta-log-content">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="min-w-0 truncate font-mono text-sm" title={c.path}>{c.name}</h3>
        <Badge variant="outline">{c.label}</Badge>
        {c.is_baseline && <Badge variant="info">table was rebuilt from this</Badge>}
        <CopyButton text={c.path} label="Copy location" />
        <span className="ml-auto text-xs text-muted-foreground">{formatBytes(c.size_bytes)} · {formatTs(c.mtime_ms)}</span>
      </div>
      {c.content_type === 'actions' && (
        <>
          <p className="text-sm">{formatNumber(c.total)} action(s): {Object.entries(c.action_counts ?? {}).map(([k, n]) => `${n} ${k}`).join(', ') || 'none'}.{c.truncated ? ' Showing the first ones.' : ''}</p>
          <JsonViewer value={(c.actions ?? []) as never} title="Actions" filename={`${c.name}.json`} height={360} />
        </>
      )}
      {c.content_type === 'checkpoint' && (
        <>
          <KeyValue items={[
            { label: 'Rows (actions) in the file', value: formatNumber(c.rows_total) }, { label: 'Row groups', value: formatNumber(c.row_groups) },
            { label: 'Action counts', value: Object.entries(c.action_counts ?? {}).map(([k, n]) => `${n} ${k}`).join(', ') || '—' },
          ]} />
          <Section title="Columns" description="A checkpoint stores one row per action; each column holds one kind of action.">
            <SimpleTable caption="Checkpoint columns" dense rows={c.columns ?? []} rowKey={(x) => x.name}
              columns={[{ key: 'n', header: 'Column', cell: (x) => <span className="font-mono">{x.name}</span> }, { key: 't', header: 'Type', cell: (x) => <span className="break-all font-mono text-muted-foreground">{x.type}</span> }]} />
          </Section>
          <JsonViewer value={(c.rows ?? []) as never} title={`Rows${c.truncated ? ' (first ones)' : ''}`} filename={`${c.name}.json`} height={360} />
        </>
      )}
      {c.content_type === 'json' && <JsonViewer value={c.content as never} title="Content" filename={`${c.name}.json`} height={260} />}
      {c.content_type === 'unsupported' && <p className="text-sm text-muted-foreground">{c.note ?? 'This file type is not displayed.'}</p>}
    </div>
  )
}

function FileContent({ tableRef, name }: { tableRef: string; name: string }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'logfile', name], queryFn: () => deltaApi.logFile(tableRef, name) })
  return <QueryBoundary query={q} rows={4}>{(c) => <Content c={c} />}</QueryBoundary>
}

export function LogTab({ tableRef }: { tableRef: string }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'delta', 'log'], queryFn: () => deltaApi.log(tableRef) })
  const [kind, setKind] = React.useState('')
  const [text, setText] = React.useState('')
  const [open, setOpen] = React.useState<string | null>(null)
  return (
    <div className="space-y-4">
      <QueryBoundary query={q} rows={6}>
        {(log) => {
          const s = log.summary
          const rows = log.items.filter((f) => matchesKind(f, kind) && (!text || f.name.toLowerCase().includes(text.toLowerCase())))
          return (
            <>
              {s.missing_commit_files.length > 0 && (
                <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm">
                  <b>Commit files are missing</b> for version(s) {s.missing_commit_files.slice(0, 10).join(', ')}{s.missing_commit_files.length > 10 ? ' …' : ''}. Readers can only skip a gap if a later checkpoint covers it.
                </p>
              )}
              {!s.history_complete && <p role="status" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-sm">The table was rebuilt from checkpoint {s.loaded_from_checkpoint}; commit files before it are listed but were not read.</p>}
              {log.truncated && <p role="status" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-sm">The log has more files than can be listed; only the first ones are shown.</p>}
              <div className="grid gap-3 md:grid-cols-4">
                <StatCard label="JSON commits" value={formatNumber(s.commits)} hint={s.first_commit_file == null ? 'none' : `versions ${s.first_commit_file}–${s.latest_commit_file}`} />
                <StatCard label="Checkpoints" value={formatNumber(s.checkpoint_versions.length)} hint={s.latest_checkpoint == null ? 'none yet' : `latest at version ${s.latest_checkpoint}`} />
                <StatCard label="_last_checkpoint" value={s.has_last_checkpoint ? 'present' : 'absent'} hint={s.has_last_checkpoint ? 'points readers at the latest checkpoint' : 'readers scan the directory instead'} />
                <StatCard label="Log size" value={formatBytes(s.bytes)} hint={`${formatNumber(s.files)} files · ${s.crc_files} checksums · ${s.compacted_files} compacted`} />
              </div>
              <Section title="_delta_log" description={`${log.log_location} — the table's transaction log. Select a file to see what is inside it.`}>
                <div className="mb-2 flex flex-wrap items-center gap-2">
                  <Select aria-label="Filter by file type" className="h-8 w-52 text-xs" value={kind} onChange={(e) => setKind(e.target.value)}>{KIND_FILTERS.map((k) => <option key={k.v} value={k.v}>{k.l}</option>)}</Select>
                  <Input aria-label="Filter by file name" className="h-8 w-56 text-xs" placeholder="Filter by name" value={text} onChange={(e) => setText(e.target.value)} />
                  <span className="text-xs text-muted-foreground">{formatNumber(rows.length)} of {formatNumber(log.items.length)} files</span>
                </div>
                <SimpleTable caption="Delta transaction log files" dense rows={rows} rowKey={(f) => f.name} onRowClick={(f) => setOpen(f.name)} empty="No log files match."
                  columns={[
                    { key: 'n', header: 'File', cell: (f) => <span className={f.name === open ? 'break-all font-mono font-semibold text-primary' : 'break-all font-mono'}>{f.name}</span> },
                    { key: 'k', header: 'Type', cell: (f) => <Badge variant={f.kind === 'checkpoint' ? 'info' : 'outline'}>{f.label}</Badge> },
                    { key: 'v', header: 'Version', cell: (f) => versionLabel(f) },
                    { key: 's', header: 'Size', align: 'right', cell: (f) => formatBytes(f.size_bytes) },
                    { key: 'm', header: 'Modified', cell: (f) => formatTs(f.mtime_ms) },
                    { key: 'a', header: 'Actions', align: 'right', cell: (f) => (f.actions == null ? '' : formatNumber(f.actions)) },
                    { key: 'st', header: 'Used by OTF Lens', cell: (f) => <span title={f.note}><Badge variant={STATE_VARIANT[f.state] ?? 'outline'}>{f.state}</Badge></span> },
                  ]} />
              </Section>
            </>
          )
        }}
      </QueryBoundary>
      {open && <Section title="File contents"><FileContent tableRef={tableRef} name={open} /></Section>}
    </div>
  )
}
