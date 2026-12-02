import * as React from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation } from '@tanstack/react-query'
import { Bell, CheckCircle2, ChevronDown, Command, Database, Keyboard, ListChecks, LogOut, Moon, Search, Star, Sun, Table2, User as UserIcon, XCircle, Info, AlertTriangle, Loader2, Clock, Contrast } from 'lucide-react'
import { authApi } from '@/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Progress } from '@/components/ui/card'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { Popover, PopoverContent, PopoverTrigger, Tooltip } from '@/components/ui/tabs'
import { Select } from '@/components/ui/input'
import { cancelJob } from '@/lib/jobs'
import { queryClient } from '@/lib/queryClient'
import { tableLabelFromRef, useActiveTableRef, useConnections, useFavorites, useRecents } from '@/hooks/useTable'
import { useAuthStore, useJobStore, useNotifications, useUiStore, type Theme, type ToastLevel } from '@/stores'
import { formatTs, cn } from '@/lib/utils'
import { Breadcrumbs } from './Breadcrumbs'

const LEVEL_ICON: Record<ToastLevel, React.ReactNode> = {
  success: <CheckCircle2 className="h-4 w-4 text-success" />, error: <XCircle className="h-4 w-4 text-destructive" />,
  info: <Info className="h-4 w-4 text-info" />, warning: <AlertTriangle className="h-4 w-4 text-warning" />,
}

function ConnectionSelector() {
  const conns = useConnections()
  const active = useUiStore((s) => s.activeConnectionId)
  const set = useUiStore((s) => s.setActiveConnection)
  const navigate = useNavigate()
  React.useEffect(() => {
    if (conns.data && conns.data.length && (active === null || !conns.data.some((c) => c.id === active))) set(conns.data[0].id)
  }, [conns.data, active, set])
  return (
    <div className="hidden items-center gap-1.5 md:flex">
      <Database className="h-4 w-4 text-muted-foreground" aria-hidden />
      <Select aria-label="Connection" className="h-8 w-48 text-xs" value={active ?? ''} onChange={(e) => { set(Number(e.target.value)); navigate('/catalog') }} disabled={!conns.data?.length}>
        {!conns.data?.length && <option value="">No connections</option>}
        {conns.data?.map((c) => <option key={c.id} value={c.id}>{c.name}{c.is_demo ? ' (demo)' : ''}</option>)}
      </Select>
    </div>
  )
}

function TableSelector() {
  const favs = useFavorites()
  const recents = useRecents()
  const navigate = useNavigate()
  const ref = useActiveTableRef()
  const label = ref ? tableLabelFromRef(ref).split('/').slice(-2).join('/') : 'Select table'
  const open = (r: string) => navigate(`/t/${encodeURIComponent(r)}`)
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" className="max-w-[14rem]" aria-label="Table selector">
          <Table2 className="h-3.5 w-3.5 shrink-0" /> <span className="truncate">{label}</span> <ChevronDown className="h-3 w-3 shrink-0" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-72">
        <DropdownMenuLabel>Favorites</DropdownMenuLabel>
        {!favs.data?.length && <p className="px-2 py-1 text-xs text-muted-foreground">Star a table in the catalog to pin it here.</p>}
        {favs.data?.map((f) => <DropdownMenuItem key={f.table_ref} onSelect={() => open(f.table_ref)}><Star className="h-3.5 w-3.5 text-warning" /><span className="truncate">{f.label ?? tableLabelFromRef(f.table_ref)}</span></DropdownMenuItem>)}
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Recent</DropdownMenuLabel>
        {!recents.data?.length && <p className="px-2 py-1 text-xs text-muted-foreground">No tables opened yet.</p>}
        {recents.data?.slice(0, 8).map((r) => <DropdownMenuItem key={r.table_ref} onSelect={() => open(r.table_ref)}><Clock className="h-3.5 w-3.5" /><span className="truncate">{r.label ?? tableLabelFromRef(r.table_ref)}</span></DropdownMenuItem>)}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => navigate('/catalog')}><Database className="h-3.5 w-3.5" /> Browse catalog…</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

function JobTrayButton() {
  const jobs = useJobStore((s) => s.jobs)
  const dismiss = useJobStore((s) => s.dismiss)
  const clear = useJobStore((s) => s.clearFinished)
  const list = Object.values(jobs).filter((j) => !j.dismissed).sort((a, b) => b.createdAt - a.createdAt)
  const active = list.filter((j) => j.status === 'queued' || j.status === 'running').length
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Background jobs${active ? `, ${active} running` : ''}`} className="relative">
          {active ? <Loader2 className="h-4 w-4 animate-spin text-primary" /> : <ListChecks className="h-4 w-4" />}
          {active > 0 && <span className="absolute -right-0.5 -top-0.5 rounded-full bg-primary px-1 text-[10px] text-primary-foreground">{active}</span>}
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-96">
        <div className="mb-2 flex items-center justify-between"><h2 className="text-sm font-semibold">Background jobs</h2><Button size="xs" variant="ghost" onClick={clear}>Clear finished</Button></div>
        {list.length === 0 && <p className="py-4 text-center text-xs text-muted-foreground">No jobs yet. Scans, diagnostics and reports appear here.</p>}
        <ul className="max-h-80 space-y-2 overflow-auto">
          {list.map((j) => (
            <li key={j.id} className="rounded-md border p-2 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-medium">{j.label}</span>
                <Badge variant={j.status === 'completed' ? 'success' : j.status === 'failed' ? 'destructive' : j.status === 'cancelled' ? 'warning' : 'info'}>{j.status}</Badge>
              </div>
              {(j.status === 'running' || j.status === 'queued') && <Progress value={j.progress} className="mt-1.5" label={`${j.label} progress`} />}
              <p className="mt-1 truncate text-muted-foreground">{j.error ?? j.message ?? ''}</p>
              <div className="mt-1 flex justify-end gap-1">
                {(j.status === 'running' || j.status === 'queued') && <Button size="xs" variant="outline" onClick={() => void cancelJob(j.id)}>Cancel</Button>}
                {(j.status === 'completed' || j.status === 'failed' || j.status === 'cancelled') && <Button size="xs" variant="ghost" onClick={() => dismiss(j.id)}>Dismiss</Button>}
              </div>
            </li>
          ))}
        </ul>
      </PopoverContent>
    </Popover>
  )
}

function NotificationCenter() {
  const items = useNotifications((s) => s.items)
  const markAll = useNotifications((s) => s.markAllRead)
  const clear = useNotifications((s) => s.clear)
  const unread = items.filter((i) => !i.read).length
  return (
    <Popover onOpenChange={(o) => { if (!o) markAll() }}>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Notifications${unread ? `, ${unread} unread` : ''}`} className="relative">
          <Bell className="h-4 w-4" />
          {unread > 0 && <span className="absolute -right-0.5 -top-0.5 rounded-full bg-destructive px-1 text-[10px] text-destructive-foreground">{unread}</span>}
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-96">
        <div className="mb-2 flex items-center justify-between"><h2 className="text-sm font-semibold">Notifications</h2><Button size="xs" variant="ghost" onClick={clear}>Clear all</Button></div>
        {items.length === 0 && <p className="py-4 text-center text-xs text-muted-foreground">Nothing yet.</p>}
        <ul className="max-h-96 space-y-1.5 overflow-auto">
          {items.map((i) => (
            <li key={i.id} className={cn('flex gap-2 rounded-md border p-2 text-xs', !i.read && 'bg-accent/40')}>
              <span className="mt-0.5">{LEVEL_ICON[i.level]}</span>
              <div className="min-w-0 flex-1">
                <p className="font-medium">{i.title}</p>
                {i.description && <p className="break-words text-muted-foreground">{i.description}</p>}
                <p className="mt-0.5 text-[10px] text-muted-foreground">{formatTs(i.at)}</p>
              </div>
            </li>
          ))}
        </ul>
      </PopoverContent>
    </Popover>
  )
}

const THEMES: { id: Theme; label: string; icon: React.ReactNode }[] = [
  { id: 'light', label: 'Light', icon: <Sun className="h-3.5 w-3.5" /> },
  { id: 'dark', label: 'Dark', icon: <Moon className="h-3.5 w-3.5" /> },
  { id: 'contrast', label: 'High contrast', icon: <Contrast className="h-3.5 w-3.5" /> },
]

function UserMenu({ onShortcuts }: { onShortcuts: () => void }) {
  const user = useAuthStore((s) => s.user)
  const setUser = useAuthStore((s) => s.setUser)
  const theme = useUiStore((s) => s.theme)
  const setTheme = useUiStore((s) => s.setTheme)
  const navigate = useNavigate()
  const logout = useMutation({
    mutationFn: authApi.logout,
    onSettled: () => { queryClient.clear(); setUser(null); navigate('/login', { replace: true }) },
  })
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="sm" aria-label="User menu" className="gap-1.5">
          <span className="flex h-6 w-6 items-center justify-center rounded-full bg-primary text-xs text-primary-foreground">{(user?.display_name ?? user?.username ?? '?').slice(0, 1).toUpperCase()}</span>
          <span className="hidden max-w-[8rem] truncate lg:inline">{user?.display_name ?? user?.username}</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56">
        <div className="px-2 py-1.5"><p className="flex items-center gap-1.5 text-sm font-medium"><UserIcon className="h-3.5 w-3.5" />{user?.username}</p><p className="text-xs text-muted-foreground">Role: {user?.role} · {user?.auth_source}</p></div>
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Theme</DropdownMenuLabel>
        {THEMES.map((t) => <DropdownMenuItem key={t.id} onSelect={() => setTheme(t.id)}>{t.icon}{t.label}{theme === t.id && <span className="ml-auto text-xs text-primary">●</span>}</DropdownMenuItem>)}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={onShortcuts}><Keyboard className="h-3.5 w-3.5" /> Keyboard shortcuts</DropdownMenuItem>
        <DropdownMenuItem onSelect={() => logout.mutate()}><LogOut className="h-3.5 w-3.5" /> Sign out</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function Topbar({ onSearch, onShortcuts }: { onSearch: () => void; onShortcuts: () => void }) {
  return (
    <header className="flex h-12 shrink-0 items-center gap-3 border-b bg-card px-4">
      <div className="min-w-0 flex-1"><Breadcrumbs /></div>
      <button type="button" onClick={onSearch} aria-label="Search tables and commands" className="hidden h-8 w-64 items-center gap-2 rounded-md border border-input bg-background px-2.5 text-xs text-muted-foreground hover:bg-accent lg:flex">
        <Search className="h-3.5 w-3.5" /> <span className="flex-1 text-left">Search tables…</span>
        <kbd className="inline-flex items-center gap-0.5 rounded border bg-muted px-1 font-mono text-[10px]"><Command className="h-2.5 w-2.5" />K</kbd>
      </button>
      <Tooltip content="Search (Ctrl+K)"><Button variant="ghost" size="icon" className="lg:hidden" aria-label="Search" onClick={onSearch}><Search className="h-4 w-4" /></Button></Tooltip>
      <ConnectionSelector />
      <TableSelector />
      <JobTrayButton />
      <NotificationCenter />
      <UserMenu onShortcuts={onShortcuts} />
    </header>
  )
}
