import * as React from 'react'
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from 'lucide-react'
import { useNotifications, type ToastLevel } from '@/stores'
import { cn } from '@/lib/utils'

const ICON: Record<ToastLevel, React.ReactNode> = {
  success: <CheckCircle2 className="h-4 w-4 text-success" />, error: <XCircle className="h-4 w-4 text-destructive" />,
  info: <Info className="h-4 w-4 text-info" />, warning: <AlertTriangle className="h-4 w-4 text-warning" />,
}

function ToastItem({ id, level, title, description }: { id: number; level: ToastLevel; title: string; description?: string | null }) {
  const dismiss = useNotifications((s) => s.dismiss)
  React.useEffect(() => {
    const h = setTimeout(() => dismiss(id), level === 'error' ? 12000 : 5000)
    return () => clearTimeout(h)
  }, [id, level, dismiss])
  return (
    <div role={level === 'error' ? 'alert' : 'status'} className={cn('pointer-events-auto flex w-80 animate-fade-in gap-2 rounded-lg border bg-card p-3 text-sm shadow-lg', level === 'error' && 'border-destructive/50')}>
      <span className="mt-0.5">{ICON[level]}</span>
      <div className="min-w-0 flex-1">
        <p className="font-medium">{title}</p>
        {description && <p className="mt-0.5 break-words text-xs text-muted-foreground">{description}</p>}
      </div>
      <button type="button" aria-label="Dismiss notification" className="h-5 w-5 rounded text-muted-foreground hover:bg-accent" onClick={() => dismiss(id)}><X className="h-4 w-4" /></button>
    </div>
  )
}

export function Toaster() {
  const items = useNotifications((s) => s.items)
  const visible = items.filter((i) => i.toast).slice(0, 4)
  return (
    <div aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-[80] flex flex-col gap-2">
      {visible.map((t) => <ToastItem key={t.id} {...t} />)}
    </div>
  )
}
