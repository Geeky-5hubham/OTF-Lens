import { NavLink } from 'react-router-dom'
import { PanelLeftClose, PanelLeftOpen } from 'lucide-react'
import { NAV_GROUPS, NAV_ITEMS, navState } from '@/lib/nav'
import { useActiveTableRef, useCapabilities, useTableOverview } from '@/hooks/useTable'
import { useAuthStore, useUiStore } from '@/stores'
import { Tooltip } from '@/components/ui/tabs'
import { cn } from '@/lib/utils'

export function Sidebar() {
  const collapsed = useUiStore((s) => s.sidebarCollapsed)
  const toggle = useUiStore((s) => s.toggleSidebar)
  const user = useAuthStore((s) => s.user)
  const tableRef = useActiveTableRef()
  const overview = useTableOverview(tableRef)
  const caps = useCapabilities()

  return (
    <aside className={cn('flex shrink-0 flex-col bg-sidebar text-sidebar-foreground transition-[width] duration-150', collapsed ? 'w-14' : 'w-60')} aria-label="Sidebar">
      <div className="flex h-12 items-center gap-2 border-b border-white/10 px-3">
        <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-primary text-primary-foreground" aria-hidden>
          <svg viewBox="0 0 32 32" className="h-5 w-5"><circle cx="16" cy="16" r="7" fill="none" stroke="currentColor" strokeWidth="3" /><path d="M21.5 21.5 27 27" stroke="currentColor" strokeWidth="3" strokeLinecap="round" /></svg>
        </div>
        {!collapsed && <span className="text-base font-semibold tracking-tight">OTF Lens</span>}
      </div>
      <nav aria-label="Primary" className="flex-1 overflow-y-auto px-2 py-3">
        {NAV_GROUPS.map((g) => {
          const items = NAV_ITEMS.filter((i) => i.group === g.id).map((item) => ({ item, state: navState(item, { user, tableRef, table: overview.data?.table, capabilities: caps.data }) })).filter((x) => x.state.visible)
          if (items.length === 0) return null
          return (
            <div key={g.id} className="mb-3">
              {!collapsed && <p className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-wider opacity-60">{g.label}</p>}
              <ul className="space-y-0.5">
                {items.map(({ item, state }) => {
                  const Icon = item.icon
                  const body = (
                    <>
                      <Icon className="h-4 w-4 shrink-0" aria-hidden />
                      {!collapsed && <span className="truncate">{item.label}</span>}
                      {collapsed && <span className="sr-only">{item.label}</span>}
                    </>
                  )
                  const base = 'flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm'
                  return (
                    <li key={item.id}>
                      {state.disabled ? (
                        <Tooltip content={state.reason ?? 'Unavailable'} side="right">
                          <span role="link" aria-disabled="true" tabIndex={0} data-nav={item.id} className={cn(base, 'cursor-not-allowed opacity-40')}>{body}</span>
                        </Tooltip>
                      ) : (
                        <Tooltip content={item.label} side="right">
                          <div>
                            <NavLink
                              to={state.href}
                              end={item.id === 'overview' || item.id === 'catalog'}
                              data-nav={item.id}
                              aria-label={collapsed ? item.label : undefined}
                              className={({ isActive }) => cn(base, 'hover:bg-white/10', isActive && 'bg-white/15 font-medium text-white')}
                            >
                              {body}
                            </NavLink>
                          </div>
                        </Tooltip>
                      )}
                    </li>
                  )
                })}
              </ul>
            </div>
          )
        })}
      </nav>
      <button type="button" onClick={toggle} aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'} className="flex h-10 items-center gap-2 border-t border-white/10 px-4 text-xs opacity-80 hover:bg-white/10 hover:opacity-100">
        {collapsed ? <PanelLeftOpen className="h-4 w-4" /> : <><PanelLeftClose className="h-4 w-4" /> Collapse</>}
      </button>
    </aside>
  )
}
