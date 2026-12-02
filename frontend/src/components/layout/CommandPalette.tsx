import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Search, Star, Clock, Table2, CornerDownLeft } from 'lucide-react'
import { connectionsApi } from '@/api'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { NAV_ITEMS, navState } from '@/lib/nav'
import { tableLabelFromRef, useActiveTableRef, useCapabilities, useFavorites, useRecents, useTableOverview } from '@/hooks/useTable'
import { useAuthStore } from '@/stores'
import { cn } from '@/lib/utils'

interface Command { id: string; group: string; label: string; hint?: string; icon: React.ReactNode; run: () => void }

function useDebounced<T>(value: T, ms = 250): T {
  const [v, setV] = React.useState(value)
  React.useEffect(() => {
    const h = setTimeout(() => setV(value), ms)
    return () => clearTimeout(h)
  }, [value, ms])
  return v
}

/** Ctrl+K command palette: jump to pages, recent/favorite tables, and live table search via GET /search/tables. */
export function CommandPalette({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const navigate = useNavigate()
  const [q, setQ] = React.useState('')
  const [active, setActive] = React.useState(0)
  const user = useAuthStore((s) => s.user)
  const tableRef = useActiveTableRef()
  const overview = useTableOverview(tableRef)
  const caps = useCapabilities()
  const recents = useRecents()
  const favorites = useFavorites()
  const dq = useDebounced(q.trim())
  const search = useQuery({ queryKey: ['search', dq], queryFn: () => connectionsApi.search({ q: dq, max_candidates: 100 }), enabled: open && dq.length >= 2 })

  const go = React.useCallback((to: string) => { onOpenChange(false); navigate(to) }, [navigate, onOpenChange])

  const commands = React.useMemo<Command[]>(() => {
    const out: Command[] = []
    const ql = q.trim().toLowerCase()
    for (const item of NAV_ITEMS) {
      const st = navState(item, { user, tableRef, table: overview.data?.table, capabilities: caps.data })
      if (!st.visible || st.disabled) continue
      if (ql && !item.label.toLowerCase().includes(ql)) continue
      const Icon = item.icon
      out.push({ id: `nav:${item.id}`, group: 'Go to', label: item.label, icon: <Icon className="h-4 w-4" />, run: () => go(st.href) })
    }
    const seen = new Set<string>()
    const addTable = (ref: string, label: string, group: string, icon: React.ReactNode, hint?: string) => {
      if (seen.has(ref)) return
      seen.add(ref)
      out.push({ id: `table:${ref}`, group, label, hint, icon, run: () => go(`/t/${encodeURIComponent(ref)}`) })
    }
    if (ql.length >= 2) {
      for (const h of search.data?.items ?? []) addTable(h.table_ref, h.ident, 'Tables', <Table2 className="h-4 w-4" />, h.connection)
    }
    for (const f of favorites.data ?? []) if (!ql || (f.label ?? tableLabelFromRef(f.table_ref)).toLowerCase().includes(ql)) addTable(f.table_ref, f.label ?? tableLabelFromRef(f.table_ref), 'Favorites', <Star className="h-4 w-4" />)
    for (const r of recents.data ?? []) if (!ql || (r.label ?? tableLabelFromRef(r.table_ref)).toLowerCase().includes(ql)) addTable(r.table_ref, r.label ?? tableLabelFromRef(r.table_ref), 'Recent tables', <Clock className="h-4 w-4" />)
    return out
  }, [q, user, tableRef, overview.data, caps.data, search.data, favorites.data, recents.data, go])

  React.useEffect(() => { setActive(0) }, [q])
  React.useEffect(() => { if (!open) setQ('') }, [open])

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive((a) => Math.min(commands.length - 1, a + 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(0, a - 1)) }
    else if (e.key === 'Enter') { e.preventDefault(); commands[active]?.run() }
  }

  let lastGroup = ''
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent hideClose className="top-[18%] max-h-[70vh] translate-y-0">
        <DialogTitle className="sr-only">Command palette</DialogTitle>
        <DialogDescription className="sr-only">Search tables and jump to pages</DialogDescription>
        <div className="flex items-center gap-2 border-b px-4">
          <Search className="h-4 w-4 text-muted-foreground" aria-hidden />
          <input
            autoFocus
            role="combobox"
            aria-expanded
            aria-controls="palette-list"
            aria-activedescendant={commands[active] ? `palette-${active}` : undefined}
            aria-label="Search tables or jump to a page"
            placeholder="Search tables (min 2 characters) or jump to a page…"
            className="h-12 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={onKey}
          />
          {search.isFetching && <span className="text-xs text-muted-foreground">Searching…</span>}
        </div>
        <ul id="palette-list" role="listbox" aria-label="Results" className="min-h-0 flex-1 overflow-auto p-1.5">
          {commands.length === 0 && <li className="px-3 py-6 text-center text-sm text-muted-foreground">{search.isError ? 'Search failed' : 'No results'}</li>}
          {commands.map((c, i) => {
            const header = c.group !== lastGroup
            lastGroup = c.group
            return (
              <React.Fragment key={c.id}>
                {header && <li role="presentation" className="px-3 pb-1 pt-2 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">{c.group}</li>}
                <li id={`palette-${i}`} role="option" aria-selected={i === active} onMouseEnter={() => setActive(i)} onClick={c.run}
                  className={cn('flex cursor-pointer items-center gap-2.5 rounded-md px-3 py-2 text-sm', i === active && 'bg-accent')}>
                  <span className="text-muted-foreground">{c.icon}</span>
                  <span className="min-w-0 flex-1 truncate">{c.label}</span>
                  {c.hint && <span className="truncate text-xs text-muted-foreground">{c.hint}</span>}
                  {i === active && <CornerDownLeft className="h-3.5 w-3.5 text-muted-foreground" aria-hidden />}
                </li>
              </React.Fragment>
            )
          })}
        </ul>
      </DialogContent>
    </Dialog>
  )
}
