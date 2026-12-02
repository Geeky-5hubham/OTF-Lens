import * as React from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Bot, Loader2, Send, Sparkles, Trash2, X } from 'lucide-react'
import { assistantApi, errorMessage } from '@/api'
import type { AssistantAnswer, ChatTurn } from '@/api'
import { Markdown } from '@/components/common/Markdown'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { useSelectedSnapshot } from '@/stores'

interface Message {
  id: number
  role: 'user' | 'assistant'
  content: string
  meta?: AssistantAnswer
  error?: { title: string; hint?: string | null; correlationId?: string | null }
}

export const STARTERS = [
  'What changed in the latest snapshot?',
  'Is the table healthy?',
  'Are there orphan or missing files?',
  'How did the schema evolve?',
  'Who writes to this table?',
]

let seq = 1

function AssistantMessage({ m, tableRef, onFollowup }: { m: Message; tableRef: string; onFollowup: (q: string) => void }) {
  const meta = m.meta
  return (
    <div className="space-y-2">
      {m.error ? (
        <div role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-xs">
          <p className="font-medium">{m.error.title}</p>
          {m.error.hint && <p className="text-muted-foreground">{m.error.hint}</p>}
        </div>
      ) : (
        <Markdown source={m.content} />
      )}
      {meta?.assumptions?.length ? <p className="text-[11px] italic text-muted-foreground">{meta.assumptions.join(' ')}</p> : null}
      {meta?.llm_error && <p role="status" className="text-[11px] text-warning">The AI model was unavailable, so this is the rule-based answer. {meta.llm_error}</p>}
      {meta?.tool_trace?.length ? (
        <p className="text-[11px] text-muted-foreground" data-testid="tool-trace">
          Looked at:{' '}
          {meta.tool_trace.map((c, i) => (
            <span key={`${c.tool}-${i}`} className={cn('mr-1 rounded bg-muted px-1 py-0.5 font-mono', c.ok === false && 'text-destructive')} title={c.error ?? JSON.stringify(c.args ?? {})}>{c.tool}</span>
          ))}
        </p>
      ) : null}
      {meta?.sources?.length ? (
        <p className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="text-muted-foreground">See:</span>
          {meta.sources.map((s) => <Link key={s.label + s.path} to={`/t/${encodeURIComponent(tableRef)}${s.path}`} className="rounded border px-1.5 py-0.5 text-primary hover:bg-accent">{s.label}</Link>)}
        </p>
      ) : null}
      {meta && Object.keys(meta.facts).length > 0 && (
        <details className="text-[11px] text-muted-foreground">
          <summary className="cursor-pointer select-none">Evidence used ({meta.mode === 'llm' ? 'sent to the model, redacted' : 'measured values'})</summary>
          <pre className="mt-1 max-h-48 overflow-auto rounded bg-muted p-2 font-mono text-[10px]">{JSON.stringify(meta.facts, null, 2)}</pre>
        </details>
      )}
      {meta?.rules_answer && (
        <details className="text-[11px] text-muted-foreground">
          <summary className="cursor-pointer select-none">Show the rule-based answer</summary>
          <div className="mt-1 rounded bg-muted p-2"><Markdown source={meta.rules_answer} /></div>
        </details>
      )}
      {meta?.followups?.length ? (
        <div className="flex flex-wrap gap-1.5">
          {meta.followups.map((f) => <button key={f} type="button" onClick={() => onFollowup(f)} className="rounded-full border px-2 py-0.5 text-[11px] hover:bg-accent">{f}</button>)}
        </div>
      ) : null}
    </div>
  )
}

/** Floating assistant for the open table. Answers come from measured metadata (see the mode badge). */
export function ChatPanel({ tableRef }: { tableRef: string }) {
  const [open, setOpen] = React.useState(false)
  const [messages, setMessages] = React.useState<Message[]>([])
  const [draft, setDraft] = React.useState('')
  const [snapshot] = useSelectedSnapshot(tableRef)
  const endRef = React.useRef<HTMLDivElement>(null)
  const inputRef = React.useRef<HTMLTextAreaElement>(null)
  const status = useQuery({ queryKey: ['table', tableRef, 'assistant', 'status'], queryFn: () => assistantApi.status(tableRef), enabled: open, staleTime: 5 * 60_000 })

  React.useEffect(() => setMessages([]), [tableRef])
  React.useEffect(() => { endRef.current?.scrollIntoView?.({ block: 'end' }) }, [messages, open])
  React.useEffect(() => { if (open) inputRef.current?.focus() }, [open])
  React.useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const ask = useMutation({
    mutationFn: ({ q, history }: { q: string; history: ChatTurn[] }) => assistantApi.ask(tableRef, q, history, snapshot),
    onSuccess: (res) => setMessages((m) => [...m, { id: seq++, role: 'assistant', content: res.answer, meta: res }]),
    onError: (e) => setMessages((m) => [...m, { id: seq++, role: 'assistant', content: '', error: errorMessage(e) }]),
  })

  const send = (text: string) => {
    const q = text.trim()
    if (!q || ask.isPending) return
    const history: ChatTurn[] = messages.filter((m) => !m.error).map((m) => ({ role: m.role, content: m.content }))
    setMessages((m) => [...m, { id: seq++, role: 'user', content: q }])
    setDraft('')
    ask.mutate({ q, history })
  }

  if (!open) {
    return (
      <Button className="fixed bottom-4 right-4 z-40 rounded-full shadow-lg" onClick={() => setOpen(true)} aria-label="Open the table assistant">
        <Sparkles className="h-4 w-4" /> Ask about this table
      </Button>
    )
  }
  return (
    <section role="dialog" aria-label="Table assistant" className="fixed bottom-4 right-4 z-40 flex h-[min(640px,calc(100vh-6rem))] w-[min(420px,calc(100vw-2rem))] flex-col rounded-xl border bg-card shadow-2xl">
      <header className="flex items-center gap-2 border-b px-3 py-2">
        <Bot className="h-4 w-4 text-primary" aria-hidden />
        <h2 className="text-sm font-semibold">Table assistant</h2>
        {status.data && (
          <Badge variant={status.data.mode === 'llm' ? 'info' : 'muted'} title={status.data.note}>{status.data.mode === 'llm' ? `AI · ${status.data.provider ? `${status.data.provider} · ` : ''}${status.data.model}` : 'Rule-based'}</Badge>
        )}
        <div className="ml-auto flex gap-1">
          <Button size="icon-sm" variant="ghost" aria-label="Clear conversation" disabled={!messages.length} onClick={() => setMessages([])}><Trash2 className="h-3.5 w-3.5" /></Button>
          <Button size="icon-sm" variant="ghost" aria-label="Close assistant" onClick={() => setOpen(false)}><X className="h-3.5 w-3.5" /></Button>
        </div>
      </header>
      <div className="min-h-0 flex-1 space-y-3 overflow-auto px-3 py-2" role="log" aria-live="polite" aria-label="Conversation">
        {messages.length === 0 && (
          <div className="space-y-2 text-sm">
            <p>Ask about <b>this table</b>, for example what changed between two snapshots. Answers are computed from the table's real metadata{status.data?.mode === 'llm' ? ' by the configured model, which can look things up itself (read-only); table metadata is sent to it, redacted' : '; nothing leaves OTF Lens'}.</p>
            {snapshot && <p className="text-xs text-muted-foreground">Snapshot {snapshot} is selected: questions without a snapshot refer to it.</p>}
            <div className="flex flex-wrap gap-1.5">
              {STARTERS.map((s) => <button key={s} type="button" onClick={() => send(s)} className="rounded-full border px-2.5 py-1 text-xs hover:bg-accent">{s}</button>)}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <div key={m.id} className={cn('text-sm', m.role === 'user' && 'ml-8 rounded-lg bg-primary/10 px-3 py-2')}>
            {m.role === 'user' ? m.content : <AssistantMessage m={m} tableRef={tableRef} onFollowup={send} />}
          </div>
        ))}
        {ask.isPending && <p className="flex items-center gap-2 text-xs text-muted-foreground" role="status"><Loader2 className="h-3 w-3 animate-spin" /> Looking at the metadata…</p>}
        <div ref={endRef} />
      </div>
      <form className="flex items-end gap-2 border-t p-2" onSubmit={(e) => { e.preventDefault(); send(draft) }}>
        <label className="sr-only" htmlFor="assistant-input">Your question</label>
        <textarea
          id="assistant-input" ref={inputRef} rows={2} maxLength={1000} value={draft} onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(draft) } }}
          placeholder="e.g. What changed between snapshot 123… and 456…?"
          className="min-h-[44px] flex-1 resize-none rounded-md border border-input bg-background px-2 py-1.5 text-sm"
        />
        <Button type="submit" size="icon" aria-label="Send question" disabled={!draft.trim() || ask.isPending}><Send className="h-4 w-4" /></Button>
      </form>
    </section>
  )
}
