import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ArrowRight, FileText, GitCommit, ListTree, Rows3, ScrollText, Database } from 'lucide-react'
import { filesApi } from '@/api'
import type { FileLineage } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { EntryStatusBadge, OperationBadge } from '@/components/common/badges'
import { QueryBoundary } from '@/components/common/feedback'
import { SimpleTable } from '@/components/common/SimpleTable'
import { basename, formatTs } from '@/lib/utils'

/** "Investigation chain": file → manifest entry → manifest → manifest list → snapshot → metadata file. */
export function LineageChain({ lineage, tableRef }: { lineage: FileLineage; tableRef: string }) {
  return (
    <ol className="space-y-3" aria-label="Lineage chain">
      {lineage.chain.map((c, i) => (
        <li key={i} className="rounded-lg border p-3">
          <div className="flex flex-wrap items-stretch gap-1.5 text-xs">
            {[
              { icon: <FileText className="h-3.5 w-3.5" />, label: 'Data file', value: basename(c.file), title: c.file },
              { icon: <Rows3 className="h-3.5 w-3.5" />, label: 'Manifest entry', value: <EntryStatusBadge status={c.entry_status} /> },
              { icon: <ListTree className="h-3.5 w-3.5" />, label: 'Manifest', value: basename(c.manifest), title: c.manifest },
              { icon: <ScrollText className="h-3.5 w-3.5" />, label: 'Manifest list', value: c.manifest_list ? basename(c.manifest_list) : '—', title: c.manifest_list ?? undefined },
              { icon: <GitCommit className="h-3.5 w-3.5" />, label: 'Snapshot', value: <Link className="font-mono text-primary hover:underline" to={`/t/${encodeURIComponent(tableRef)}/snapshots/${c.snapshot_id}`}>{c.snapshot_id}</Link>, extra: <span className="flex items-center gap-1"><OperationBadge op={c.operation} /><span className="text-muted-foreground">{formatTs(c.timestamp_ms)}</span></span> },
              { icon: <Database className="h-3.5 w-3.5" />, label: 'Metadata file', value: basename(c.metadata_file), title: c.metadata_file },
            ].map((s, j, arr) => (
              <div key={j} className="flex items-center gap-1.5">
                <div className="min-w-[7rem] max-w-[14rem] rounded-md border bg-muted/40 px-2 py-1.5" title={s.title}>
                  <div className="flex items-center gap-1 text-[10px] uppercase tracking-wide text-muted-foreground">{s.icon}{s.label}</div>
                  <div className="truncate font-mono">{s.value}</div>
                  {s.extra}
                </div>
                {j < arr.length - 1 && <ArrowRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />}
              </div>
            ))}
          </div>
        </li>
      ))}
    </ol>
  )
}

export function FileHistoryDrawer({ tableRef, path, onClose }: { tableRef: string; path: string | null; onClose: () => void }) {
  const history = useQuery({ queryKey: ['table', tableRef, 'file-history', path], queryFn: () => filesApi.history(tableRef, path!), enabled: !!path })
  const lineage = useQuery({ queryKey: ['table', tableRef, 'file-lineage', path], queryFn: () => filesApi.lineage(tableRef, path!), enabled: !!path })
  return (
    <Dialog open={!!path} onOpenChange={(o) => !o && onClose()}>
      <DialogContent side="right" className="w-[min(98vw,1000px)]">
        <DialogHeader><DialogTitle>File history & lineage</DialogTitle><DialogDescription className="break-all font-mono">{path}</DialogDescription></DialogHeader>
        <DialogBody className="space-y-5">
          <section><h3 className="mb-2 text-sm font-semibold">Manifest entries that reference this file</h3>
            <QueryBoundary query={history}>
              {(h) => (
                <div className="space-y-3">
                  <p className="text-xs text-muted-foreground">First added in snapshot <span className="font-mono">{h.first_snapshot ?? '—'}</span> · live in {h.live_in_snapshots.length} snapshot(s)</p>
                  <SimpleTable caption="File history entries" rows={h.entries} rowKey={(_, i) => i} columns={[
                    { key: 's', header: 'Entry status', cell: (e) => <EntryStatusBadge status={e.entry_status} /> },
                    { key: 'a', header: 'Added in', cell: (e) => e.added_in_snapshot ? <Link className="font-mono text-primary hover:underline" to={`/t/${encodeURIComponent(tableRef)}/snapshots/${e.added_in_snapshot}`}>{e.added_in_snapshot}</Link> : '—' },
                    { key: 'q', header: 'Seq', align: 'right', cell: (e) => e.sequence_number ?? '—' }, { key: 'm', header: 'Manifest', cell: (e) => <span className="font-mono" title={e.manifest}>{basename(e.manifest)}</span> },
                    { key: 'r', header: 'Referenced by snapshots', cell: (e) => <span className="flex flex-wrap gap-1">{e.referenced_by_snapshots.slice(0, 12).map((s) => <Badge key={s} variant="outline" className="font-mono">{s}</Badge>)}{e.referenced_by_snapshots.length > 12 && <span>+{e.referenced_by_snapshots.length - 12}</span>}</span> },
                  ]} />
                </div>
              )}
            </QueryBoundary>
          </section>
          <section><h3 className="mb-2 text-sm font-semibold">Investigation chain</h3>
            <QueryBoundary query={lineage}>{(l) => <LineageChain lineage={l} tableRef={tableRef} />}</QueryBoundary>
          </section>
        </DialogBody>
      </DialogContent>
    </Dialog>
  )
}
