import { Link } from 'react-router-dom'
import { Clock, Database, Plug, Star } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { PageHeader, Section } from '@/components/common/blocks'
import { EmptyState, LoadingBlock } from '@/components/common/feedback'
import { tableLabelFromRef, useCapabilities, useConnections, useFavorites, useRecents } from '@/hooks/useTable'
import { formatIso } from '@/lib/utils'
import { useAuthStore } from '@/stores'

export default function OverviewPage() {
  const user = useAuthStore((s) => s.user)
  const conns = useConnections()
  const favs = useFavorites()
  const recents = useRecents()
  const caps = useCapabilities()
  const open = (r: string) => `/t/${encodeURIComponent(r)}`
  return (
    <div className="p-4">
      <PageHeader title={`Welcome${user?.display_name ? `, ${user.display_name}` : ''}`} description="Explore, analyze and troubleshoot open table format metadata. Everything shown here is read from your catalogs and storage — OTF Lens never modifies tables."
        actions={<Button asChild><Link to="/catalog"><Database className="h-4 w-4" /> Open Catalog Explorer</Link></Button>} />
      {caps.data?.demo_mode && <div role="note" className="mb-4 rounded-md border border-warning/50 bg-warning/10 px-3 py-2 text-sm">Demo mode is on: the sample connection serves generated Iceberg tables, not production data.</div>}
      <div className="grid gap-4 lg:grid-cols-2">
        <Section title="Connections" actions={<Button asChild size="sm" variant="outline"><Link to="/connections"><Plug className="h-3.5 w-3.5" /> Manage</Link></Button>}>
          {conns.isPending ? <LoadingBlock rows={2} /> : !conns.data?.length ? (
            <EmptyState title="No connections yet" description="Create a connection to a catalog or storage location to start browsing tables." action={<Button asChild size="sm"><Link to="/connections">Create connection</Link></Button>} />
          ) : (
            <ul className="divide-y">
              {conns.data.map((c) => (
                <li key={c.id} className="flex items-center gap-2 py-2 text-sm">
                  <span className="min-w-0 flex-1 truncate font-medium">{c.name}</span>
                  {c.is_demo && <Badge variant="warning">demo</Badge>}
                  <Badge variant={c.shared ? 'info' : 'muted'}>{c.shared ? 'shared' : 'private'}</Badge>
                  <Badge variant="outline">{c.catalog_type} · {c.storage_type}</Badge>
                </li>
              ))}
            </ul>
          )}
        </Section>
        <Section title="Format support">
          {caps.isPending ? <LoadingBlock rows={3} /> : (
            <ul className="space-y-2">
              {caps.data?.formats.map((f) => (
                <li key={f.format} className="flex items-center gap-2 text-sm">
                  <span className="flex-1">{f.name}</span>
                  <Badge variant={f.status === 'supported' ? 'success' : 'muted'}>{f.status === 'supported' ? 'supported' : `${f.status} · not yet available`}</Badge>
                </li>
              ))}
            </ul>
          )}
        </Section>
        <Section title="Favorites" actions={<Star className="h-4 w-4 text-warning" />}>
          {favs.isPending ? <LoadingBlock rows={2} /> : !favs.data?.length ? <p className="text-sm text-muted-foreground">Star tables in the catalog to pin them here.</p> : (
            <ul className="divide-y">{favs.data.map((f) => <li key={f.table_ref} className="py-2 text-sm"><Link className="text-primary hover:underline" to={open(f.table_ref)}>{f.label ?? tableLabelFromRef(f.table_ref)}</Link></li>)}</ul>
          )}
        </Section>
        <Section title="Recently opened" actions={<Clock className="h-4 w-4 text-muted-foreground" />}>
          {recents.isPending ? <LoadingBlock rows={2} /> : !recents.data?.length ? <p className="text-sm text-muted-foreground">Tables you open will show up here.</p> : (
            <ul className="divide-y">{recents.data.map((r) => <li key={r.table_ref} className="flex items-center justify-between gap-2 py-2 text-sm"><Link className="truncate text-primary hover:underline" to={open(r.table_ref)}>{r.label ?? tableLabelFromRef(r.table_ref)}</Link><span className="shrink-0 text-xs text-muted-foreground">{formatIso(r.opened_at)}</span></li>)}</ul>
          )}
        </Section>
      </div>
    </div>
  )
}
