import * as React from 'react'
import { Check, Copy, Link2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Tooltip } from '@/components/ui/tabs'
import { Card, CardContent } from '@/components/ui/card'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { absoluteUrl, copyText, cn } from '@/lib/utils'
import { notify } from '@/stores'

function ManualCopyDialog({ text, onClose }: { text: string | null; onClose: () => void }) {
  return (
    <Dialog open={text !== null} onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Copy manually</DialogTitle>
          <DialogDescription>Automatic copying was blocked by your browser. Select the text and press Ctrl+C (or Cmd+C on Mac). Clipboard access may require HTTPS.</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <textarea aria-label="Text to copy" readOnly value={text ?? ''} autoFocus onFocus={(e) => e.currentTarget.select()} className="min-h-32 w-full rounded-md border bg-background p-2 font-mono text-sm" />
        </DialogBody>
      </DialogContent>
    </Dialog>
  )
}

export function CopyButton({ text, label = 'Copy', className, size = 'icon-sm', showLabel }: { text: string | (() => string); label?: string; className?: string; size?: 'icon-sm' | 'icon' | 'sm' | 'xs'; showLabel?: boolean }) {
  const [done, setDone] = React.useState(false)
  const [manualText, setManualText] = React.useState<string | null>(null)
  const onClick = async () => {
    const value = typeof text === 'function' ? text() : text
    if (await copyText(value)) {
      setDone(true)
      setTimeout(() => setDone(false), 1500)
    } else setManualText(value)
  }
  return (
    <>
    <Tooltip content={done ? 'Copied' : label}>
      <Button variant="ghost" size={showLabel ? 'xs' : size} className={className} onClick={() => void onClick()} aria-label={label}>
        {done ? <Check className="h-3.5 w-3.5 text-success" /> : <Copy className="h-3.5 w-3.5" />}
        {showLabel && <span>{done ? 'Copied' : label}</span>}
      </Button>
    </Tooltip>
    <ManualCopyDialog text={manualText} onClose={() => setManualText(null)} />
    </>
  )
}

/** Copies a permalink (current location by default) to the clipboard. */
export function CopyLinkButton({ path, label = 'Copy link', className }: { path?: string; label?: string; className?: string }) {
  const [done, setDone] = React.useState(false)
  const [manualText, setManualText] = React.useState<string | null>(null)
  return (
    <>
    <Button
      variant="outline"
      size="sm"
      className={className}
      onClick={async () => {
        const url = absoluteUrl(path ?? `${window.location.pathname}${window.location.search}`)
        if (await copyText(url)) {
          setDone(true)
          notify.success('Link copied', url)
          setTimeout(() => setDone(false), 1500)
        } else setManualText(url)
      }}
    >
      {done ? <Check className="h-3.5 w-3.5 text-success" /> : <Link2 className="h-3.5 w-3.5" />} {label}
    </Button>
    <ManualCopyDialog text={manualText} onClose={() => setManualText(null)} />
    </>
  )
}

export function PageHeader({ title, description, actions, className, icon }: { title: React.ReactNode; description?: React.ReactNode; actions?: React.ReactNode; className?: string; icon?: React.ReactNode }) {
  return (
    <div className={cn('mb-4 flex flex-wrap items-start justify-between gap-3', className)}>
      <div className="min-w-0">
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">{icon}{title}</h1>
        {description && <p className="mt-0.5 max-w-3xl text-sm text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

export function StatCard({ label, value, hint, icon, tone }: { label: string; value: React.ReactNode; hint?: React.ReactNode; icon?: React.ReactNode; tone?: 'default' | 'warning' | 'danger' | 'success' }) {
  return (
    <Card className={cn(tone === 'warning' && 'border-warning/50', tone === 'danger' && 'border-destructive/50', tone === 'success' && 'border-success/50')}>
      <CardContent className="p-3">
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span>{label}</span>
          {icon}
        </div>
        <div className="mt-1 truncate text-xl font-semibold tabular-nums" title={typeof value === 'string' ? value : undefined}>{value}</div>
        {hint && <div className="mt-0.5 truncate text-[11px] text-muted-foreground">{hint}</div>}
      </CardContent>
    </Card>
  )
}

export function KeyValue({ items, className, mono }: { items: { label: string; value: React.ReactNode; copy?: string }[]; className?: string; mono?: boolean }) {
  return (
    <dl className={cn('grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1.5 text-sm', className)}>
      {items.map((it) => (
        <React.Fragment key={it.label}>
          <dt className="text-muted-foreground">{it.label}</dt>
          <dd className={cn('min-w-0 break-all', mono && 'font-mono text-xs')}>
            {it.value ?? '—'}
            {it.copy && <CopyButton text={it.copy} className="ml-1 inline-flex align-middle" />}
          </dd>
        </React.Fragment>
      ))}
    </dl>
  )
}

export function Section({ title, description, actions, children, className }: { title: React.ReactNode; description?: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <section className={cn('rounded-lg border bg-card shadow-sm', className)}>
      <header className="flex flex-wrap items-start justify-between gap-2 border-b px-4 py-2.5">
        <div>
          <h2 className="text-sm font-semibold">{title}</h2>
          {description && <p className="text-xs text-muted-foreground">{description}</p>}
        </div>
        {actions}
      </header>
      <div className="p-4">{children}</div>
    </section>
  )
}

/** Banner used on every what-if surface. */
export function SimulationBanner({ children }: { children?: React.ReactNode }) {
  return (
    <div role="note" className="flex items-center gap-2 rounded-md border border-info/40 bg-info/10 px-3 py-2 text-xs">
      <span className="font-semibold uppercase tracking-wide text-info">Simulation — nothing is modified</span>
      {children && <span className="text-muted-foreground">{children}</span>}
    </div>
  )
}
