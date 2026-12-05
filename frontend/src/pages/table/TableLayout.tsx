import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, Outlet, useLocation } from 'react-router-dom'
import { AlertTriangle, RefreshCw, Star } from 'lucide-react'
import { connectionsApi, tablesApi } from '@/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { CopyLinkButton } from '@/components/common/blocks'
import { ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { SnapshotPicker } from '@/features/SnapshotPicker'
import { ChatPanel } from '@/features/assistant/ChatPanel'
import { SaveInvestigationButton } from '@/features/investigations'
import { NAV_ITEMS, navState } from '@/lib/nav'
import { invalidateTable } from '@/lib/queryClient'
import { toastApiError } from '@/lib/errors'
import { relativeTime } from '@/lib/utils'
import { useCapabilities, useFavorites, useTableOverview, useTableRef } from '@/hooks/useTable'
import { notify, useAuthStore, useUiStore } from '@/stores'

function FreshnessBanner({ tableRef }: { tableRef: string }) {
  const q = useQuery({ queryKey: ['table', tableRef, 'freshness'], queryFn: () => tablesApi.freshness(tableRef), refetchInterval: 30_000, refetchIntervalInBackground: false })
  const refresh = useMutation({
    mutationFn: () => tablesApi.refresh(tableRef),
    onSuccess: async () => { await invalidateTable(tableRef); notify.success('Table metadata refreshed') },
    onError: (e) => toastApiError(e, 'Refresh failed'),
  })
  if (q.isError) return <p className="text-xs text-muted-foreground" role="status">Freshness check unavailable: {q.error instanceof Error ? q.error.message : 'error'}</p>
  if (!q.data) return null
  if (!q.data.stale) {
    return <p className="text-[11px] text-muted-foreground" data-testid="fresh-note">Metadata is current · checked {relativeTime(q.data.last_checked_at_ms)}</p>
  }
  return (
    <div role="alert" data-testid="stale-banner" className="flex flex-wrap items-center gap-3 rounded-md border border-warning/60 bg-warning/15 px-3 py-2 text-sm">
      <AlertTriangle className="h-4 w-4 shrink-0 text-warning" aria-hidden />
      <div className="min-w-0 flex-1">
        <p className="font-medium">A newer version of this table's metadata is available.</p>
        <p className="text-xs text-muted-foreground">{q.data.message} Loaded v{q.data.loaded_metadata_version ?? '?'} · latest v{q.data.latest_metadata_version ?? '?'}.</p>
      </div>
      <Button size="sm" loading={refresh.isPending} onClick={() => refresh.mutate()}><RefreshCw className="h-3.5 w-3.5" /> Refresh</Button>
    </div>
  )
}

function FavoriteToggle({ tableRef, label }: { tableRef: string; label: string }) {
  const favs = useFavorites()
  const qc = useQueryClient()
  const isFav = !!favs.data?.some((f) => f.table_ref === tableRef)
  const m = useMutation({
    mutationFn: async () => { if (isFav) await connectionsApi.removeFavorite(tableRef); else await connectionsApi.addFavorite(tableRef, label) },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['favorites'] }),
    onError: (e) => toastApiError(e, 'Could not update favorites'),
  })
  return (
    <Button variant="outline" size="icon" aria-pressed={isFav} aria-label={isFav ? 'Remove from favorites' : 'Add to favorites'} onClick={() => m.mutate()} loading={m.isPending}>
      <Star className={isFav ? 'h-4 w-4 fill-warning text-warning' : 'h-4 w-4'} />
    </Button>
  )
}

export default function TableLayout() {
  const tableRef = useTableRef()
  const overview = useTableOverview(tableRef)
  const caps = useCapabilities()
  const user = useAuthStore((s) => s.user)
  const setActive = useUiStore((s) => s.setActiveTable)
  const { pathname } = useLocation()
  React.useEffect(() => { setActive(tableRef) }, [tableRef, setActive])

  if (overview.isPending) return <div className="p-6"><LoadingBlock rows={5} label="Loading table" /></div>
  if (overview.isError) {
    return (
      <div className="space-y-3 p-6">
        <ErrorPanel error={overview.error} title="Could not open this table" onRetry={() => void overview.refetch()} />
        <Button asChild variant="outline"><Link to="/catalog">Back to catalog</Link></Button>
      </div>
    )
  }
  const t = overview.data.table
  const isDelta = t.format === 'delta'
  // tables opened by storage path have the location as their identifier; show the short name and keep the full location as a tooltip
  const heading = /^([a-z][a-z0-9+.-]*:\/\/|\/|[a-z]:[\\/])/i.test(t.ident) ? t.name : t.ident
  const section = pathname.split('/')[3]
  const nav = section ? NAV_ITEMS.find((n) => n.to('x').endsWith(`/${section}`)) : undefined
  const gate = nav ? navState(nav, { user, tableRef, table: t, capabilities: caps.data }) : null
  const blocked = gate?.disabled ? gate.reason : null

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="space-y-2 border-b bg-card px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="truncate text-base font-semibold" title={t.location}>{heading}</h1>
          <Badge variant="info">{t.format} v{t.format_version}</Badge>
          {caps.data && caps.data.formats.find((f) => f.format === t.format)?.status === 'contract-only' && <Badge variant="warning">contract-only · not yet available</Badge>}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <SnapshotPicker tableRef={tableRef} label={isDelta ? 'Version' : 'Snapshot'} />
            <FavoriteToggle tableRef={tableRef} label={t.ident} />
            <SaveInvestigationButton tableRef={tableRef} />
            <CopyLinkButton />
          </div>
        </div>
        <FreshnessBanner tableRef={tableRef} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {blocked ? (
          <div role="status" className="m-6 rounded-lg border border-dashed p-8 text-center">
            <p className="font-medium">{nav?.label} is not available for this table</p>
            <p className="mt-1 text-sm text-muted-foreground">{blocked}</p>
            {isDelta && <Button asChild variant="outline" size="sm" className="mt-3"><Link to={`/t/${encodeURIComponent(tableRef)}/delta`}>Open the Delta Explorer</Link></Button>}
          </div>
        ) : (
          <Outlet />
        )}
      </div>
      {!blocked && !isDelta && <ChatPanel tableRef={tableRef} />}
    </div>
  )
}
