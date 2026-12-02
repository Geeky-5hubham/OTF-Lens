import * as React from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { BookOpen, CheckCircle2, CircleSlash, Loader2, XCircle } from 'lucide-react'
import { connectionsApi, systemApi } from '@/api'
import type { ConnectionTestResult, TestStage } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Markdown } from '@/components/common/Markdown'
import { ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { toastApiError } from '@/lib/errors'

export const STAGE_ORDER = ['catalog', 'storage', 'metadata', 'manifests', 'data_files'] as const
const STAGE_LABEL: Record<string, string> = { catalog: 'Catalog', storage: 'Storage', metadata: 'Table metadata', manifests: 'Manifests', data_files: 'Data files' }

function StageIcon({ status }: { status: string }) {
  if (status === 'ok') return <CheckCircle2 className="h-4 w-4 text-success" aria-hidden />
  if (status === 'skipped') return <CircleSlash className="h-4 w-4 text-muted-foreground" aria-hidden />
  return <XCircle className="h-4 w-4 text-destructive" aria-hidden />
}

/** Renders the 5 diagnostic stages exactly as returned by the API (status, message, hint). */
export function TestResultPanel({ result }: { result: ConnectionTestResult }) {
  const byStage = new Map<string, TestStage>(result.stages.map((s) => [s.stage, s]))
  const ordered: TestStage[] = [
    ...STAGE_ORDER.map((k) => byStage.get(k)).filter((x): x is TestStage => !!x),
    ...result.stages.filter((s) => !(STAGE_ORDER as readonly string[]).includes(s.stage)),
  ]
  return (
    <section aria-label="Connection test result" className="space-y-2">
      <div className="flex items-center gap-2">
        <Badge variant={result.ok ? 'success' : 'destructive'}>{result.ok ? 'All stages passed' : 'Test failed'}</Badge>
      </div>
      <ol className="space-y-1.5">
        {ordered.map((s) => (
          <li key={s.stage} data-stage={s.stage} data-status={s.status} className="rounded-md border p-2.5 text-sm">
            <div className="flex items-center gap-2">
              <StageIcon status={s.status} />
              <span className="font-medium">{STAGE_LABEL[s.stage] ?? s.stage}</span>
              <Badge variant={s.status === 'ok' ? 'success' : s.status === 'skipped' ? 'muted' : 'destructive'} className="ml-auto">{s.status}</Badge>
            </div>
            {s.message && s.message !== 'OK' && <p className="mt-1 text-xs">{s.message}</p>}
            {s.hint && <p className="mt-1 text-xs text-muted-foreground">Hint: {s.hint}</p>}
            {s.details && Object.keys(s.details).length > 0 && (
              <dl className="mt-1.5 grid grid-cols-[max-content_1fr] gap-x-3 text-[11px] text-muted-foreground">
                {Object.entries(s.details).map(([k, v]) => (<React.Fragment key={k}><dt>{k}</dt><dd className="break-all font-mono">{typeof v === 'object' ? JSON.stringify(v) : String(v)}</dd></React.Fragment>))}
              </dl>
            )}
          </li>
        ))}
      </ol>
    </section>
  )
}

export function TestConnectionDialog({ connectionId, name, open, onOpenChange }: { connectionId: number | null; name: string; open: boolean; onOpenChange: (o: boolean) => void }) {
  const m = useMutation({ mutationFn: (id: number) => connectionsApi.test(id), onError: (e) => toastApiError(e, 'Connection test failed to run') })
  React.useEffect(() => { if (open && connectionId !== null) m.mutate(connectionId) // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, connectionId])
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader><DialogTitle>Test connection</DialogTitle><DialogDescription>{name}: catalog → storage → metadata → manifests → data files</DialogDescription></DialogHeader>
        <DialogBody>
          {m.isPending && <div className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Running 5-stage test…</div>}
          {m.isError && <ErrorPanel error={m.error} />}
          {m.data && <TestResultPanel result={m.data} />}
        </DialogBody>
        <DialogFooter><Button variant="outline" onClick={() => connectionId !== null && m.mutate(connectionId)} loading={m.isPending}>Run again</Button><Button onClick={() => onOpenChange(false)}>Close</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function GuidesDrawer({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const list = useQuery({ queryKey: ['guides'], queryFn: systemApi.guides, enabled: open })
  const [name, setName] = React.useState<string | null>(null)
  const doc = useQuery({ queryKey: ['guide', name], queryFn: () => systemApi.guide(name!), enabled: !!name })
  React.useEffect(() => { if (list.data?.items.length && !name) setName(list.data.items[0].name) }, [list.data, name])
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent side="right" className="w-[min(96vw,820px)]">
        <DialogHeader><DialogTitle className="flex items-center gap-2"><BookOpen className="h-4 w-4" /> Setup guides</DialogTitle><DialogDescription>Catalog and storage provider walkthroughs.</DialogDescription></DialogHeader>
        <div className="flex min-h-0 flex-1">
          <nav aria-label="Guides" className="w-48 shrink-0 overflow-auto border-r p-2">
            {list.isPending && <LoadingBlock rows={3} />}
            {list.isError && <ErrorPanel error={list.error} />}
            <ul className="space-y-0.5">{list.data?.items.map((g) => (
              <li key={g.name}><button type="button" aria-current={g.name === name} onClick={() => setName(g.name)} className={`w-full rounded px-2 py-1.5 text-left text-sm hover:bg-accent ${g.name === name ? 'bg-accent font-medium' : ''}`}>{g.title}</button></li>
            ))}</ul>
            {list.data && list.data.items.length === 0 && <p className="p-2 text-xs text-muted-foreground">No guides are installed on the server.</p>}
          </nav>
          <div className="min-w-0 flex-1 overflow-auto p-5">
            {doc.isPending && name && <LoadingBlock rows={6} />}
            {doc.isError && <ErrorPanel error={doc.error} />}
            {doc.data && <Markdown source={doc.data} />}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
