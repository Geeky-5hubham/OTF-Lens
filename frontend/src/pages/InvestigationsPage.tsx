import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useParams } from 'react-router-dom'
import { ExternalLink, Pencil, Search, Trash2 } from 'lucide-react'
import { investigationsApi } from '@/api'
import type { Investigation } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { CopyLinkButton, PageHeader } from '@/components/common/blocks'
import { EmptyState, ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { SaveInvestigationDialog, restoreInvestigation } from '@/features/investigations'
import { tableLabelFromRef } from '@/hooks/useTable'
import { toastApiError } from '@/lib/errors'
import { formatIso } from '@/lib/utils'
import { notify, useAuthStore, usePermission } from '@/stores'

function OpenById({ id }: { id: number }) {
  const navigate = useNavigate()
  const q = useQuery({ queryKey: ['investigations', id], queryFn: () => investigationsApi.get(id) })
  React.useEffect(() => { if (q.data) navigate(restoreInvestigation(q.data), { replace: true }) }, [q.data, navigate])
  if (q.isError) return <div className="p-6"><ErrorPanel error={q.error} title="Could not open investigation" /></div>
  return <div className="p-6"><LoadingBlock label="Opening investigation" /></div>
}

export default function InvestigationsPage() {
  const { id } = useParams()
  if (id) return <OpenById id={Number(id)} />
  return <InvestigationList />
}

function InvestigationList() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const user = useAuthStore((s) => s.user)
  const canWrite = usePermission('investigations:write')
  const q = useQuery({ queryKey: ['investigations', 'list'], queryFn: () => investigationsApi.list().then((r) => r.items) })
  const [editing, setEditing] = React.useState<Investigation | undefined>()
  const [deleting, setDeleting] = React.useState<Investigation | null>(null)
  const remove = useMutation({
    mutationFn: (i: Investigation) => investigationsApi.remove(i.id),
    onSuccess: async () => { await qc.invalidateQueries({ queryKey: ['investigations'] }); notify.success('Investigation deleted'); setDeleting(null) },
    onError: (e) => toastApiError(e, 'Could not delete investigation'),
  })
  const mine = (i: Investigation) => user?.role === 'admin' || i.owner === user?.username
  return (
    <div className="p-4">
      <PageHeader title="Investigations" icon={<Search className="h-5 w-5" />} description="Save a bookmark of your analysis so you or a teammate can resume it later. Open a table, select a snapshot or view, then choose “Save investigation” in the table header. Sharing an investigation does not grant access to its connection." />
      {q.isPending ? <LoadingBlock rows={3} /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : q.data.length === 0 ? (
        <EmptyState title="No investigations yet" description={canWrite ? 'Open a table, set up filters or comparisons, then click “Save investigation” in the header.' : 'Your role is read-only for investigations; shared ones appear here.'} />
      ) : (
        <div className="grid gap-3 lg:grid-cols-2 2xl:grid-cols-3">
          {q.data.map((i) => (
            <Card key={i.id} data-testid={`investigation-${i.id}`}>
              <CardContent className="space-y-2">
                <div className="flex items-center gap-2"><h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{i.name}</h2><Badge variant={i.shared ? 'info' : 'muted'}>{i.shared ? 'shared' : 'private'}</Badge></div>
                <p className="truncate text-xs text-muted-foreground" title={i.table_ref}>{tableLabelFromRef(i.table_ref)}</p>
                <dl className="grid grid-cols-[max-content_1fr] gap-x-3 text-xs"><dt className="text-muted-foreground">Snapshot</dt><dd className="font-mono">{i.snapshot_id ?? 'current'}</dd><dt className="text-muted-foreground">Nodes</dt><dd className="truncate font-mono">{i.selected_nodes.join(', ') || '—'}</dd><dt className="text-muted-foreground">Comparisons</dt><dd>{i.comparisons.length}</dd><dt className="text-muted-foreground">Owner</dt><dd>{i.owner ?? '—'}</dd><dt className="text-muted-foreground">Updated</dt><dd>{formatIso(i.updated_at)}</dd></dl>
                {i.diagnostics && <p className="text-xs">Diagnostics at save: overall <b>{String(i.diagnostics.overall)}</b>, {(i.diagnostics.failed as string[] | undefined)?.length ?? 0} failed check(s)</p>}
                {i.notes && <p className="line-clamp-3 whitespace-pre-wrap rounded bg-muted/50 p-2 text-xs">{i.notes}</p>}
                <div className="flex flex-wrap gap-1.5 pt-1">
                  <Button size="sm" onClick={() => navigate(`/investigations/${i.id}`)}><ExternalLink className="h-3.5 w-3.5" /> Open</Button>
                  <CopyLinkButton path={`/investigations/${i.id}`} />
                  {mine(i) && canWrite && <Button size="sm" variant="outline" onClick={() => setEditing(i)}><Pencil className="h-3.5 w-3.5" /> Edit</Button>}
                  {mine(i) && canWrite && <Button size="sm" variant="ghost" className="text-destructive" onClick={() => setDeleting(i)}><Trash2 className="h-3.5 w-3.5" /> Delete</Button>}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
      {editing && <SaveInvestigationDialog tableRef={editing.table_ref} existing={editing} open onOpenChange={(o) => !o && setEditing(undefined)} />}
      <ConfirmDialog open={!!deleting} onOpenChange={(o) => !o && setDeleting(null)} destructive title="Delete investigation?" confirmLabel="Delete" loading={remove.isPending}
        description={<>“{deleting?.name}” will be removed for everyone it is shared with.</>} onConfirm={() => deleting && remove.mutate(deleting)} />
    </div>
  )
}
