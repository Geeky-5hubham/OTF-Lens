import * as React from 'react'
import type { UseQueryResult } from '@tanstack/react-query'
import { AlertTriangle, Inbox, RefreshCw } from 'lucide-react'
import { ApiError, errorMessage } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/card'
import { cn } from '@/lib/utils'

export function ErrorPanel({ error, onRetry, className, title }: { error: unknown; onRetry?: () => void; className?: string; title?: string }) {
  const m = errorMessage(error)
  const status = error instanceof ApiError ? error.status : undefined
  return (
    <div role="alert" className={cn('rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm', className)}>
      <div className="flex items-start gap-3">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" aria-hidden />
        <div className="min-w-0 flex-1 space-y-1">
          <p className="font-medium text-destructive">{title ?? m.title}</p>
          {title && <p>{m.title}</p>}
          {m.hint && <p className="text-muted-foreground">Hint: {m.hint}</p>}
          <p className="font-mono text-[11px] text-muted-foreground">
            {[status ? `HTTP ${status}` : null, m.code, m.correlationId ? `ref ${m.correlationId}` : null].filter(Boolean).join(' · ')}
          </p>
        </div>
        {onRetry && (
          <Button size="sm" variant="outline" onClick={onRetry}>
            <RefreshCw className="h-3.5 w-3.5" /> Retry
          </Button>
        )}
      </div>
    </div>
  )
}

export function EmptyState({ icon, title, description, action, className }: { icon?: React.ReactNode; title: string; description?: React.ReactNode; action?: React.ReactNode; className?: string }) {
  return (
    <div className={cn('flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed p-8 text-center', className)}>
      <div className="text-muted-foreground">{icon ?? <Inbox className="h-8 w-8" aria-hidden />}</div>
      <p className="font-medium">{title}</p>
      {description && <p className="max-w-md text-xs text-muted-foreground">{description}</p>}
      {action}
    </div>
  )
}

export function LoadingBlock({ rows = 4, className, label = 'Loading' }: { rows?: number; className?: string; label?: string }) {
  return (
    <div role="status" aria-label={label} className={cn('space-y-2', className)}>
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-8" style={{ width: `${100 - ((i * 13) % 35)}%` }} />
      ))}
      <span className="sr-only">{label}…</span>
    </div>
  )
}

/** Renders skeleton / error / empty / content for a TanStack Query result. */
export function QueryBoundary<T>({
  query, children, rows, empty, className,
}: {
  query: UseQueryResult<T>
  children: (data: T) => React.ReactNode
  rows?: number
  empty?: (data: T) => boolean
  className?: string
}) {
  if (query.isPending) return <LoadingBlock rows={rows} className={className} />
  if (query.isError) return <ErrorPanel error={query.error} onRetry={() => void query.refetch()} className={className} />
  if (empty?.(query.data)) return <EmptyState title="Nothing to show" className={className} />
  return <>{children(query.data)}</>
}

export class ErrorBoundary extends React.Component<{ children: React.ReactNode; resetKey?: unknown }, { error: Error | null }> {
  state = { error: null as Error | null }
  static getDerivedStateFromError(error: Error) {
    return { error }
  }
  componentDidUpdate(prev: { resetKey?: unknown }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null })
  }
  componentDidCatch(error: Error) {
    console.error('UI error boundary caught', error)
  }
  render() {
    if (!this.state.error) return this.props.children
    return (
      <div role="alert" className="m-6 rounded-lg border border-destructive/40 bg-destructive/10 p-6">
        <h2 className="text-base font-semibold text-destructive">Something went wrong in this view</h2>
        <p className="mt-1 text-sm">{this.state.error.message}</p>
        <div className="mt-3 flex gap-2">
          <Button size="sm" variant="outline" onClick={() => this.setState({ error: null })}>Try again</Button>
          <Button size="sm" variant="ghost" onClick={() => window.location.reload()}>Reload page</Button>
        </div>
      </div>
    )
  }
}
