import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Database, FolderClosed, FolderOpen, Search, Star, Table2, Link2 } from 'lucide-react'
import { connectionsApi } from '@/api'
import type { CatalogTable, Connection, SearchHit, SearchParams } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, Input, Select } from '@/components/ui/input'
import { PageHeader, Section } from '@/components/common/blocks'
import { EmptyState, ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { VirtualTree } from '@/components/tree/VirtualTree'
import { useLazyTree } from '@/components/tree/useLazyTree'
import { tableLabelFromRef, useConnections, useFavorites, useRecents } from '@/hooks/useTable'
import { toastApiError } from '@/lib/errors'
import { formatTs } from '@/lib/utils'
import { useUiStore } from '@/stores'

interface CatNode { id: string; kind: 'namespace' | 'table'; label: string; ns?: string; table?: CatalogTable }
const getId = (n: CatNode) => n.id
const hasChildren = (n: CatNode) => n.kind === 'namespace'

export function useOpenTable() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { connectionId: number; ident: string }) => connectionsApi.openTable(v.connectionId, v.ident),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ['recents'] })
      navigate(`/t/${encodeURIComponent(res.table_ref)}`)
    },
    onError: (e) => toastApiError(e, 'Could not open table'),
  })
}

function CatalogTree({ conn }: { conn: Connection }) {
  const open = useOpenTable()
  const tree = useLazyTree<CatNode>({
    getId, hasChildren, resetKey: conn.id,
    fetchChildren: async (parentId) => {
      if (conn.catalog_type === 'path') return { nodes: [], hasMore: false }
      const parent = parentId?.startsWith('ns:') ? parentId.slice(3) : undefined
      const nsRes = await connectionsApi.namespaces(conn.id, parent)
      const nodes: CatNode[] = nsRes.items.map((n) => ({ id: `ns:${n.name}`, kind: 'namespace', label: n.namespace[n.namespace.length - 1] ?? n.name, ns: n.name }))
      if (parent) {
        const t = await connectionsApi.tables(conn.id, parent)
        nodes.push(...t.items.map((x): CatNode => ({ id: `tbl:${x.ident}`, kind: 'table', label: x.name, table: x })))
      }
      return { nodes, hasMore: false }
    },
  })
  if (conn.catalog_type === 'path') {
    return <EmptyState title="Path-only connection" description="This connection has no catalog to browse. Use “Open by storage path” and enter a table location inside an allowed prefix." />
  }
  return (
    <VirtualTree<CatNode>
      rows={tree.rows} ariaLabel={`Catalog ${conn.name}`} height={420}
      onToggle={tree.toggle} onExpand={tree.expand} onCollapse={tree.collapse} onLoadMore={tree.loadMore} onRetry={tree.retry}
      onSelect={(n) => { if (n.kind === 'table') open.mutate({ connectionId: conn.id, ident: n.table!.ident }); else tree.toggle(n.id) }}
      renderNode={(n) => (
        <span className="flex min-w-0 items-center gap-1.5">
          {n.kind === 'namespace' ? (tree.expanded.has(n.id) ? <FolderOpen className="h-4 w-4 text-warning" /> : <FolderClosed className="h-4 w-4 text-warning" />) : <Table2 className="h-4 w-4 text-primary" />}
          <span className="truncate">{n.label}</span>
          {n.table?.format && n.table.format !== 'iceberg' && <Badge variant="info">{n.table.format}</Badge>}
        </span>
      )}
    />
  )
}

function OpenByPathDialog({ open, onOpenChange, connections, activeId }: { open: boolean; onOpenChange: (o: boolean) => void; connections: Connection[]; activeId: number | null }) {
  const [connId, setConnId] = React.useState<number | null>(activeId)
  const [loc, setLoc] = React.useState('')
  const m = useOpenTable()
  React.useEffect(() => { if (open) setConnId(activeId ?? connections[0]?.id ?? null) }, [open, activeId, connections])
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader><DialogTitle>Open table by storage path</DialogTitle><DialogDescription>Enter a table location (for example <code>s3://bucket/warehouse/db/table</code>). The table format is detected automatically; the location must be inside the connection's allowed prefixes.</DialogDescription></DialogHeader>
        <form onSubmit={(e) => { e.preventDefault(); if (connId !== null) m.mutate({ connectionId: connId, ident: loc.trim() }, { onSuccess: () => onOpenChange(false) }) }}>
          <DialogBody className="space-y-3">
            <Field label="Connection" htmlFor="obp-conn">
              <Select id="obp-conn" value={connId ?? ''} onChange={(e) => setConnId(Number(e.target.value))}>{connections.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select>
            </Field>
            <Field label="Table location" htmlFor="obp-loc"><Input id="obp-loc" required autoFocus placeholder="s3://bucket/path/to/table" value={loc} onChange={(e) => setLoc(e.target.value)} /></Field>
          </DialogBody>
          <DialogFooter><Button type="button" variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button><Button type="submit" loading={m.isPending} disabled={!loc.trim() || connId === null}>Open table</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

interface Filters { q: string; format: string; format_version: string; column: string; partition_field: string; property: string; updated_after: string }
const EMPTY: Filters = { q: '', format: '', format_version: '', column: '', partition_field: '', property: '', updated_after: '' }

export function filtersToParams(f: Filters, connection_id?: number | null): SearchParams {
  const p: SearchParams = {}
  if (f.q.trim()) p.q = f.q.trim()
  if (f.format) p.format = f.format
  if (f.format_version) p.format_version = Number(f.format_version)
  if (f.column.trim()) p.column = f.column.trim()
  if (f.partition_field.trim()) p.partition_field = f.partition_field.trim()
  if (f.property.trim()) p.property = f.property.trim()
  if (f.updated_after) p.updated_after_ms = new Date(f.updated_after).getTime()
  if (connection_id) p.connection_id = connection_id
  return p
}

function SearchPanel({ activeId }: { activeId: number | null }) {
  const [f, setF] = React.useState<Filters>(EMPTY)
  const [params, setParams] = React.useState<SearchParams | null>(null)
  const favs = useFavorites()
  const qc = useQueryClient()
  const open = useOpenTable()
  const q = useQuery({ queryKey: ['search', 'catalog', params], queryFn: () => connectionsApi.search(params!), enabled: params !== null })
  const favSet = new Set(favs.data?.map((x) => x.table_ref))
  const toggleFav = useMutation({
    mutationFn: async (h: SearchHit) => { if (favSet.has(h.table_ref)) await connectionsApi.removeFavorite(h.table_ref); else await connectionsApi.addFavorite(h.table_ref, h.ident) },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['favorites'] }),
    onError: (e) => toastApiError(e, 'Could not update favorites'),
  })
  const set = (k: keyof Filters) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setF((s) => ({ ...s, [k]: e.target.value }))
  return (
    <Section title="Search tables" description="Name filtering is instant; metadata filters load candidate tables' metadata (bounded).">
      <form className="grid gap-3 md:grid-cols-3" onSubmit={(e) => { e.preventDefault(); setParams(filtersToParams(f, activeId)) }} aria-label="Table search">
        <Field label="Name contains" htmlFor="s-q" className="md:col-span-3"><div className="relative"><Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" /><Input id="s-q" className="pl-8" placeholder="orders, sales.*…" value={f.q} onChange={set('q')} /></div></Field>
        <Field label="Format" htmlFor="s-fmt"><Select id="s-fmt" value={f.format} onChange={set('format')}><option value="">Any</option><option value="iceberg">Iceberg</option></Select></Field>
        <Field label="Format version" htmlFor="s-fv"><Select id="s-fv" value={f.format_version} onChange={set('format_version')}><option value="">Any</option><option value="1">v1</option><option value="2">v2</option><option value="3">v3</option></Select></Field>
        <Field label="Updated after" htmlFor="s-upd"><Input id="s-upd" type="date" value={f.updated_after} onChange={set('updated_after')} /></Field>
        <Field label="Has column" htmlFor="s-col"><Input id="s-col" placeholder="customer_id" value={f.column} onChange={set('column')} /></Field>
        <Field label="Partition field" htmlFor="s-pf"><Input id="s-pf" placeholder="region" value={f.partition_field} onChange={set('partition_field')} /></Field>
        <Field label="Property (key or key=value)" htmlFor="s-prop"><Input id="s-prop" placeholder="owner=data-eng" value={f.property} onChange={set('property')} /></Field>
        <div className="flex gap-2 md:col-span-3"><Button type="submit" loading={q.isFetching}><Search className="h-4 w-4" /> Search</Button><Button type="button" variant="ghost" onClick={() => { setF(EMPTY); setParams(null) }}>Reset</Button></div>
      </form>
      <div className="mt-4">
        {params === null ? <p className="text-sm text-muted-foreground">Enter a search to list matching tables across your connections.</p> : q.isPending ? <LoadingBlock rows={3} /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : (
          <>
            {q.data.candidates_truncated && <p role="status" className="mb-2 rounded border border-warning/50 bg-warning/10 px-2 py-1 text-xs">Candidate list was truncated — refine the name filter for complete results.</p>}
            {q.data.errors.length > 0 && <ul className="mb-2 text-xs text-destructive">{q.data.errors.map((e, i) => <li key={i}>{e.connection ?? e.table}: {e.error}</li>)}</ul>}
            {q.data.items.length === 0 ? <EmptyState title="No tables matched" description="Try fewer filters." /> : (
              <ul className="divide-y rounded-md border" aria-label="Search results">
                {q.data.items.map((h) => (
                  <li key={h.table_ref} className="flex items-center gap-2 px-3 py-2 text-sm">
                    <Button size="icon-sm" variant="ghost" aria-label={favSet.has(h.table_ref) ? `Unstar ${h.ident}` : `Star ${h.ident}`} onClick={() => toggleFav.mutate(h)}><Star className={favSet.has(h.table_ref) ? 'h-3.5 w-3.5 fill-warning text-warning' : 'h-3.5 w-3.5'} /></Button>
                    <button type="button" className="min-w-0 flex-1 truncate text-left font-medium text-primary hover:underline" onClick={() => open.mutate({ connectionId: h.connection_id, ident: h.ident })}>{h.ident}</button>
                    <span className="hidden text-xs text-muted-foreground sm:inline">{h.connection}</span>
                    {h.format && <Badge variant="info">{h.format}{h.format_version ? ` v${h.format_version}` : ''}</Badge>}
                    {h.last_updated_ms && <span className="hidden text-xs text-muted-foreground md:inline">{formatTs(h.last_updated_ms)}</span>}
                  </li>
                ))}
              </ul>
            )}
            <p className="mt-2 text-[11px] text-muted-foreground">{q.data.total} result(s) · {q.data.metadata_tables_loaded} tables' metadata inspected.</p>
          </>
        )}
      </div>
    </Section>
  )
}

export default function CatalogPage() {
  const conns = useConnections()
  const activeId = useUiStore((s) => s.activeConnectionId)
  const setActive = useUiStore((s) => s.setActiveConnection)
  const favs = useFavorites()
  const recents = useRecents()
  const navigate = useNavigate()
  const [byPath, setByPath] = React.useState(false)
  const conn = conns.data?.find((c) => c.id === activeId) ?? conns.data?.[0]
  return (
    <div className="p-4">
      <PageHeader title="Catalog Explorer" icon={<Database className="h-5 w-5" />} description="Browse namespaces and tables lazily, search by metadata, or open a table directly by its storage location."
        actions={<Button variant="outline" onClick={() => setByPath(true)} disabled={!conns.data?.length}><Link2 className="h-4 w-4" /> Open by storage path</Button>} />
      {conns.isPending ? <LoadingBlock /> : conns.isError ? <ErrorPanel error={conns.error} onRetry={() => void conns.refetch()} /> : !conn ? (
        <EmptyState title="No connections" description="Create a connection first." action={<Button onClick={() => navigate('/connections')}>Go to Connections</Button>} />
      ) : (
        <div className="grid gap-4 xl:grid-cols-[22rem_1fr]">
          <div className="space-y-4">
            <Section title="Browse" description="connection → namespaces → tables" actions={
              <Select aria-label="Catalog connection" className="h-8 w-44 text-xs" value={conn.id} onChange={(e) => setActive(Number(e.target.value))}>{conns.data.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select>
            }>
              <CatalogTree key={conn.id} conn={conn} />
            </Section>
          </div>
          <div className="space-y-4">
            <SearchPanel activeId={null} />
            <div className="grid gap-4 md:grid-cols-2">
              <Section title="Favorites">
                {!favs.data?.length ? <p className="text-sm text-muted-foreground">No favorites yet. Star a table from search results or its header.</p> : (
                  <ul className="divide-y">{favs.data.map((f) => <li key={f.table_ref} className="py-1.5 text-sm"><button className="text-primary hover:underline" onClick={() => navigate(`/t/${encodeURIComponent(f.table_ref)}`)}>{f.label ?? tableLabelFromRef(f.table_ref)}</button></li>)}</ul>
                )}
              </Section>
              <Section title="Recent">
                {!recents.data?.length ? <p className="text-sm text-muted-foreground">Nothing opened yet.</p> : (
                  <ul className="divide-y">{recents.data.slice(0, 10).map((f) => <li key={f.table_ref} className="py-1.5 text-sm"><button className="text-primary hover:underline" onClick={() => navigate(`/t/${encodeURIComponent(f.table_ref)}`)}>{f.label ?? tableLabelFromRef(f.table_ref)}</button></li>)}</ul>
                )}
              </Section>
            </div>
          </div>
        </div>
      )}
      <OpenByPathDialog open={byPath} onOpenChange={setByPath} connections={conns.data ?? []} activeId={conn?.id ?? null} />
    </div>
  )
}
