import { Link, useLocation, useParams } from 'react-router-dom'
import { ChevronRight } from 'lucide-react'
import { NAV_ITEMS } from '@/lib/nav'
import { tableLabelFromRef, useTableOverview } from '@/hooks/useTable'

const STATIC: Record<string, string> = {
  catalog: 'Catalog Explorer', connections: 'Connections', admin: 'Administration', investigations: 'Investigations',
}

export function useBreadcrumbs(): { label: string; to?: string }[] {
  const { pathname } = useLocation()
  const { tableRef } = useParams()
  const overview = useTableOverview(tableRef)
  const crumbs: { label: string; to?: string }[] = [{ label: 'OTF Lens', to: '/' }]
  const parts = pathname.split('/').filter(Boolean)
  if (parts[0] === 't' && tableRef) {
    const base = `/t/${encodeURIComponent(tableRef)}`
    crumbs.push({ label: 'Catalog', to: '/catalog' })
    crumbs.push({ label: overview.data?.table.ident ?? tableLabelFromRef(tableRef), to: base })
    const section = parts[2]
    if (section) {
      const nav = NAV_ITEMS.find((n) => n.to('x').endsWith(`/${section}`))
      crumbs.push({ label: nav?.label ?? section, to: parts[3] ? `${base}/${section}` : undefined })
      if (parts[3]) crumbs.push({ label: decodeURIComponent(parts[3]) })
    }
  } else if (parts[0]) {
    crumbs.push({ label: STATIC[parts[0]] ?? parts[0], to: parts[1] ? `/${parts[0]}` : undefined })
    if (parts[1]) crumbs.push({ label: decodeURIComponent(parts[1]) })
  } else {
    crumbs.push({ label: 'Overview' })
  }
  return crumbs
}

export function Breadcrumbs() {
  const crumbs = useBreadcrumbs()
  return (
    <nav aria-label="Breadcrumb" className="min-w-0">
      <ol className="flex items-center gap-1 text-sm text-muted-foreground">
        {crumbs.map((c, i) => {
          const last = i === crumbs.length - 1
          return (
            <li key={`${c.label}-${i}`} className="flex min-w-0 items-center gap-1">
              {i > 0 && <ChevronRight className="h-3.5 w-3.5 shrink-0" aria-hidden />}
              {c.to && !last ? <Link to={c.to} className="truncate rounded hover:text-foreground hover:underline">{c.label}</Link> : <span className={last ? 'truncate font-medium text-foreground' : 'truncate'} aria-current={last ? 'page' : undefined}>{c.label}</span>}
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
