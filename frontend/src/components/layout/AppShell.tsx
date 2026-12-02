import * as React from 'react'
import { Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ErrorBoundary } from '@/components/common/feedback'
import { SHORTCUTS } from '@/lib/nav'
import { useUiStore } from '@/stores'
import { CommandPalette } from './CommandPalette'
import { Sidebar } from './Sidebar'
import { Toaster } from './Toaster'
import { Topbar } from './Topbar'

export function ShortcutsDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader><DialogTitle>Keyboard shortcuts</DialogTitle><DialogDescription>Available throughout the app.</DialogDescription></DialogHeader>
        <DialogBody>
          <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-2 text-sm">
            {SHORTCUTS.map((s) => (
              <React.Fragment key={s.keys}>
                <dt><kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono text-xs">{s.keys}</kbd></dt>
                <dd className="text-muted-foreground">{s.description}</dd>
              </React.Fragment>
            ))}
          </dl>
        </DialogBody>
      </DialogContent>
    </Dialog>
  )
}

function isTyping(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null
  return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable)
}

export function AppShell() {
  const [palette, setPalette] = React.useState(false)
  const [help, setHelp] = React.useState(false)
  const toggleSidebar = useUiStore((s) => s.toggleSidebar)
  const navigate = useNavigate()
  const { pathname } = useLocation()

  React.useEffect(() => {
    let g = 0
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setPalette((v) => !v); return }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b') { e.preventDefault(); toggleSidebar(); return }
      if (isTyping(e.target) || e.ctrlKey || e.metaKey || e.altKey) return
      if (e.key === '?') { setHelp(true); return }
      if (Date.now() - g < 900) {
        g = 0
        if (e.key === 'c') navigate('/catalog')
        else if (e.key === 'o') navigate('/')
        return
      }
      if (e.key === 'g') g = Date.now()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [navigate, toggleSidebar])

  return (
    <div className="flex h-full overflow-hidden">
      <a href="#main" className="skip-link">Skip to content</a>
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar onSearch={() => setPalette(true)} onShortcuts={() => setHelp(true)} />
        <main id="main" tabIndex={-1} className="min-h-0 flex-1 overflow-auto">
          <ErrorBoundary resetKey={pathname}>
            <Outlet />
          </ErrorBoundary>
        </main>
      </div>
      <CommandPalette open={palette} onOpenChange={setPalette} />
      <ShortcutsDialog open={help} onOpenChange={setHelp} />
      <Toaster />
    </div>
  )
}
