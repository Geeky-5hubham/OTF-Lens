import * as React from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { ChevronDown, ChevronRight, ChevronUp, Download, Maximize2, Search, UnfoldVertical, FoldVertical } from 'lucide-react'
import type { Json } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog'
import { CopyButton } from '@/components/common/blocks'
import { cn, triggerDownload } from '@/lib/utils'

type Kind = 'object' | 'array' | 'string' | 'number' | 'boolean' | 'null'
export interface JsonRow { path: string; depth: number; key: string | null; kind: Kind; value: Json; open: boolean; count: number }

const kindOf = (v: Json): Kind => (v === null ? 'null' : Array.isArray(v) ? 'array' : typeof v === 'object' ? 'object' : (typeof v as 'string' | 'number' | 'boolean'))
const isContainer = (k: Kind) => k === 'object' || k === 'array'
const MAX_NODES = 60_000

export function flattenJson(root: Json, isOpen: (path: string) => boolean): JsonRow[] {
  const rows: JsonRow[] = []
  const walk = (value: Json, key: string | null, path: string, depth: number) => {
    if (rows.length > MAX_NODES) return
    const kind = kindOf(value)
    if (!isContainer(kind)) {
      rows.push({ path, depth, key, kind, value, open: false, count: 0 })
      return
    }
    const entries: [string, Json][] = Array.isArray(value) ? value.map((v, i) => [String(i), v]) : Object.entries(value as Record<string, Json>)
    const open = isOpen(path)
    rows.push({ path, depth, key, kind, value, open, count: entries.length })
    if (open) for (const [k, v] of entries) walk(v, k, Array.isArray(value) ? `${path}[${k}]` : `${path}.${k}`, depth + 1)
  }
  walk(root, null, '$', 0)
  return rows
}

function containerPaths(root: Json, limit = MAX_NODES): string[] {
  const out: string[] = []
  const walk = (v: Json, path: string) => {
    if (out.length > limit || v === null || typeof v !== 'object') return
    out.push(path)
    if (Array.isArray(v)) v.forEach((x, i) => walk(x, `${path}[${i}]`))
    else for (const [k, x] of Object.entries(v)) walk(x, `${path}.${k}`)
  }
  walk(root, '$')
  return out
}

/** Paths of nodes matching the query (key or primitive value) and the ancestor containers that must be open to show them. */
export function searchJson(root: Json, query: string): { matches: string[]; ancestors: Set<string> } {
  const q = query.trim().toLowerCase()
  const matches: string[] = []
  const ancestors = new Set<string>()
  if (!q) return { matches, ancestors }
  let seen = 0
  const walk = (v: Json, key: string | null, path: string, trail: string[]) => {
    if (++seen > MAX_NODES) return
    const hit = (key !== null && key.toLowerCase().includes(q)) || (v !== null && typeof v !== 'object' && String(v).toLowerCase().includes(q))
    if (hit) {
      matches.push(path)
      trail.forEach((p) => ancestors.add(p))
    }
    if (v !== null && typeof v === 'object') {
      const next = [...trail, path]
      if (Array.isArray(v)) v.forEach((x, i) => walk(x, String(i), `${path}[${i}]`, next))
      else for (const [k, x] of Object.entries(v)) walk(x, k, `${path}.${k}`, next)
    }
  }
  walk(root, null, '$', [])
  return { matches, ancestors }
}

function ValueText({ row, query }: { row: JsonRow; query: string }) {
  const mark = (s: string) => {
    const q = query.trim().toLowerCase()
    if (!q) return s
    const i = s.toLowerCase().indexOf(q)
    if (i < 0) return s
    return <>{s.slice(0, i)}<mark className="rounded bg-warning/40 px-0.5 text-foreground">{s.slice(i, i + q.length)}</mark>{s.slice(i + q.length)}</>
  }
  switch (row.kind) {
    case 'string': return <span className="json-string" title={String(row.value)}>"{mark(String(row.value).length > 400 ? `${String(row.value).slice(0, 400)}…` : String(row.value))}"</span>
    case 'number': return <span className="json-number">{mark(String(row.value))}</span>
    case 'boolean': return <span className="json-bool">{String(row.value)}</span>
    case 'null': return <span className="json-null">null</span>
    case 'array': return <span className="text-muted-foreground">{row.open ? '[' : `[…] ${row.count} item${row.count === 1 ? '' : 's'}`}</span>
    default: return <span className="text-muted-foreground">{row.open ? '{' : `{…} ${row.count} key${row.count === 1 ? '' : 's'}`}</span>
  }
}

export function JsonTree({ value, query, expanded, setExpanded, currentMatch, height = '100%' }: {
  value: Json
  query: string
  expanded: Set<string>
  setExpanded: React.Dispatch<React.SetStateAction<Set<string>>>
  currentMatch?: string | null
  height?: number | string
}) {
  const { ancestors } = React.useMemo(() => searchJson(value, query), [value, query])
  const rows = React.useMemo(() => flattenJson(value, (p) => expanded.has(p) || ancestors.has(p)), [value, expanded, ancestors])
  const ref = React.useRef<HTMLDivElement>(null)
  const virt = useVirtualizer({ count: rows.length, getScrollElement: () => ref.current, estimateSize: () => 22, overscan: 20, initialRect: { width: 600, height: 500 } })
  React.useEffect(() => {
    if (!currentMatch) return
    const idx = rows.findIndex((r) => r.path === currentMatch)
    if (idx >= 0) virt.scrollToIndex(idx, { align: 'center' })
  }, [currentMatch, rows, virt])
  const toggle = (path: string) => setExpanded((s) => { const n = new Set(s); if (n.has(path)) n.delete(path); else n.add(path); return n })
  return (
    <div ref={ref} className="overflow-auto font-mono text-xs" style={{ height }} role="tree" aria-label="JSON document">
      <div style={{ height: virt.getTotalSize(), position: 'relative', minWidth: '100%', width: 'max-content' }}>
        {virt.getVirtualItems().map((vi) => {
          const row = rows[vi.index]
          const container = isContainer(row.kind)
          return (
            <div
              key={row.path}
              role="treeitem"
              aria-level={row.depth + 1}
              aria-expanded={container ? row.open : undefined}
              aria-selected={row.path === currentMatch}
              className={cn('absolute left-0 flex h-[22px] min-w-full items-center whitespace-nowrap pr-3 hover:bg-accent/50', container && 'cursor-pointer', row.path === currentMatch && 'bg-warning/20')}
              style={{ transform: `translateY(${vi.start}px)`, paddingLeft: 6 + row.depth * 14 }}
              onClick={container ? () => toggle(row.path) : undefined}
            >
              {container ? (row.open ? <ChevronDown className="mr-0.5 h-3 w-3 shrink-0" /> : <ChevronRight className="mr-0.5 h-3 w-3 shrink-0" />) : <span className="mr-0.5 inline-block w-3 shrink-0" />}
              {row.key !== null && <><span className="json-key">{row.key}</span><span className="mr-1 text-muted-foreground">:</span></>}
              <ValueText row={row} query={query} />
            </div>
          )
        })}
      </div>
    </div>
  )
}

export interface JsonViewerProps {
  value: Json
  title?: string
  source?: string | null
  filename?: string
  className?: string
  /** Fixed height; by default the viewer fills its parent. */
  height?: number | string
  /** Hide the fullscreen button (used inside the fullscreen dialog itself). */
  noFullscreen?: boolean
}

/** Virtualized JSON inspector: syntax colours, search with navigation, expand/collapse, copy, download, fullscreen. */
export function JsonViewer({ value, title = 'JSON', source, filename = 'metadata.json', className, height, noFullscreen }: JsonViewerProps) {
  const [query, setQuery] = React.useState('')
  const [expanded, setExpanded] = React.useState<Set<string>>(() => new Set(['$']))
  const [cursor, setCursor] = React.useState(0)
  const [full, setFull] = React.useState(false)
  React.useEffect(() => { setExpanded(new Set(['$'])); setCursor(0) }, [value])
  const { matches } = React.useMemo(() => searchJson(value, query), [value, query])
  const text = React.useMemo(() => JSON.stringify(value, null, 2), [value])
  const current = matches.length ? matches[((cursor % matches.length) + matches.length) % matches.length] : null

  return (
    <div className={cn('flex h-full min-h-0 flex-col', className)} style={height !== undefined ? { height } : undefined}>
      <div className="flex flex-wrap items-center gap-1 border-b p-1.5">
        <div className="relative min-w-[8rem] flex-1">
          <Search className="pointer-events-none absolute left-2 top-2 h-3.5 w-3.5 text-muted-foreground" aria-hidden />
          <Input aria-label={`Search ${title}`} placeholder="Search keys and values…" className="h-7 pl-7 text-xs" value={query} onChange={(e) => { setQuery(e.target.value); setCursor(0) }}
            onKeyDown={(e) => { if (e.key === 'Enter') setCursor((c) => c + (e.shiftKey ? -1 : 1)) }} />
        </div>
        {query && (
          <>
            <span className="px-1 text-[11px] text-muted-foreground" aria-live="polite">{matches.length ? `${(((cursor % matches.length) + matches.length) % matches.length) + 1}/${matches.length}` : '0 matches'}</span>
            <Button size="icon-sm" variant="ghost" aria-label="Previous match" onClick={() => setCursor((c) => c - 1)}><ChevronUp className="h-3.5 w-3.5" /></Button>
            <Button size="icon-sm" variant="ghost" aria-label="Next match" onClick={() => setCursor((c) => c + 1)}><ChevronDown className="h-3.5 w-3.5" /></Button>
          </>
        )}
        <Button size="icon" variant="ghost" aria-label="Expand all" title="Expand all" onClick={() => setExpanded(new Set(containerPaths(value)))}><UnfoldVertical className="h-3.5 w-3.5" /></Button>
        <Button size="icon" variant="ghost" aria-label="Collapse all" title="Collapse all" onClick={() => setExpanded(new Set(['$']))}><FoldVertical className="h-3.5 w-3.5" /></Button>
        <CopyButton text={text} label="Copy JSON" size="icon" />
        <Button size="icon" variant="ghost" aria-label="Download JSON" title="Download JSON" onClick={() => triggerDownload(filename, text, 'application/json')}><Download className="h-3.5 w-3.5" /></Button>
        {!noFullscreen && <Button size="icon" variant="ghost" aria-label="Expand to fullscreen" title="Fullscreen" onClick={() => setFull(true)}><Maximize2 className="h-3.5 w-3.5" /></Button>}
      </div>
      {source && <div className="truncate border-b px-2 py-1 text-[11px] text-muted-foreground" title={source}>{source}</div>}
      <div className="min-h-0 flex-1">
        <JsonTree value={value} query={query} expanded={expanded} setExpanded={setExpanded} currentMatch={current} />
      </div>
      {!noFullscreen && (
        <Dialog open={full} onOpenChange={setFull}>
          <DialogContent side="fullscreen">
            <DialogHeader>
              <DialogTitle>{title}</DialogTitle>
              <DialogDescription>{source ?? 'Raw JSON inspector'}</DialogDescription>
            </DialogHeader>
            <div className="min-h-0 flex-1"><JsonViewer value={value} title={title} filename={filename} noFullscreen /></div>
          </DialogContent>
        </Dialog>
      )}
    </div>
  )
}
