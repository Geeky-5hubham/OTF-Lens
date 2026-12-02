import * as React from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { BookOpen, Database, Pencil, Plug, Plus, Trash2, Zap } from 'lucide-react'
import { connectionsApi } from '@/api'
import type { Connection } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { PageHeader } from '@/components/common/blocks'
import { EmptyState, ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { Card, CardContent } from '@/components/ui/card'
import { ConnectionDialog } from '@/features/connections/ConnectionDialog'
import { GuidesDrawer, TestConnectionDialog } from '@/features/connections/Panels'
import { useConnections } from '@/hooks/useTable'
import { toastApiError } from '@/lib/errors'
import { useAuthStore, notify, usePermission } from '@/stores'

export default function ConnectionsPage() {
  const q = useConnections()
  const qc = useQueryClient()
  const user = useAuthStore((s) => s.user)
  const canWrite = usePermission('connections:write')
  const canCreate = canWrite || user?.role === 'analyst' || user?.role === 'admin'
  const [editing, setEditing] = React.useState<Connection | undefined>()
  const [dialogOpen, setDialogOpen] = React.useState(false)
  const [testing, setTesting] = React.useState<Connection | null>(null)
  const [deleting, setDeleting] = React.useState<Connection | null>(null)
  const [guides, setGuides] = React.useState(false)
  const remove = useMutation({
    mutationFn: (id: number) => connectionsApi.remove(id),
    onSuccess: async () => { await qc.invalidateQueries({ queryKey: ['connections'] }); notify.success('Connection deleted'); setDeleting(null) },
    onError: (e) => toastApiError(e, 'Could not delete connection'),
  })
  const canModify = (c: Connection) => user?.role === 'admin' || (!c.is_demo && c.owner === user?.username)

  return (
    <div className="p-4">
      <PageHeader title="Connections" icon={<Plug className="h-5 w-5" />} description="Catalog and storage access profiles. Credentials are stored encrypted on the server; this page only shows secret references."
        actions={<>
          <Button variant="outline" onClick={() => setGuides(true)}><BookOpen className="h-4 w-4" /> Setup guides</Button>
          {canCreate && <Button onClick={() => { setEditing(undefined); setDialogOpen(true) }}><Plus className="h-4 w-4" /> New connection</Button>}
        </>} />
      {q.isPending ? <LoadingBlock rows={3} /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : q.data.length === 0 ? (
        <EmptyState icon={<Database className="h-8 w-8" />} title="No connections yet" description="Create a connection to a REST/Glue/filesystem catalog or a storage location." action={canCreate ? <Button onClick={() => setDialogOpen(true)}><Plus className="h-4 w-4" /> New connection</Button> : undefined} />
      ) : (
        <div className="grid gap-3 lg:grid-cols-2 2xl:grid-cols-3">
          {q.data.map((c) => (
            <Card key={c.id} data-testid={`connection-${c.id}`}>
              <CardContent className="space-y-2.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <h2 className="mr-auto min-w-0 truncate text-sm font-semibold" title={c.name}>{c.name}</h2>
                  {c.is_demo && <Badge variant="warning">demo</Badge>}
                  <Badge variant={c.shared ? 'info' : 'muted'}>{c.shared ? 'shared' : 'private'}</Badge>
                </div>
                {c.description && <p className="text-xs text-muted-foreground">{c.description}</p>}
                <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1 text-xs">
                  <dt className="text-muted-foreground">Catalog</dt><dd>{c.catalog_type}</dd>
                  <dt className="text-muted-foreground">Storage</dt><dd>{c.storage_type}</dd>
                  <dt className="text-muted-foreground">Owner</dt><dd>{c.owner ?? '—'}</dd>
                  <dt className="text-muted-foreground">Prefixes</dt><dd className="break-all font-mono">{c.allowed_prefixes.length ? c.allowed_prefixes.join(', ') : '—'}</dd>
                  {Object.entries({ ...c.catalog_config, ...c.storage_config }).filter(([k]) => k.endsWith('_ref')).map(([k, v]) => (<React.Fragment key={k}><dt className="text-muted-foreground">{k}</dt><dd className="break-all font-mono">{String(v)}</dd></React.Fragment>))}
                </dl>
                <div className="flex flex-wrap gap-1.5 pt-1">
                  <Button size="sm" variant="outline" onClick={() => setTesting(c)}><Zap className="h-3.5 w-3.5" /> Test</Button>
                  {canModify(c) && <Button size="sm" variant="outline" onClick={() => { setEditing(c); setDialogOpen(true) }}><Pencil className="h-3.5 w-3.5" /> Edit</Button>}
                  {canModify(c) && <Button size="sm" variant="ghost" className="text-destructive" onClick={() => setDeleting(c)}><Trash2 className="h-3.5 w-3.5" /> Delete</Button>}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
      <ConnectionDialog open={dialogOpen} onOpenChange={setDialogOpen} connection={editing} />
      <TestConnectionDialog open={!!testing} onOpenChange={(o) => !o && setTesting(null)} connectionId={testing?.id ?? null} name={testing?.name ?? ''} />
      <GuidesDrawer open={guides} onOpenChange={setGuides} />
      <ConfirmDialog open={!!deleting} onOpenChange={(o) => !o && setDeleting(null)} destructive title="Delete connection?" confirmLabel="Delete" loading={remove.isPending}
        description={<>This removes the connection “{deleting?.name}”. Tables opened through it will no longer be reachable until it is recreated. Stored secrets are not displayed or exported.</>}
        onConfirm={() => deleting && remove.mutate(deleting.id)} />
    </div>
  )
}
