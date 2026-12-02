import * as React from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { ChevronDown, ChevronRight, Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { TreeRow } from './useLazyTree'

export interface VirtualTreeProps<N> {
  rows: TreeRow<N>[]
  ariaLabel: string
  selectedId?: string | null
  onSelect: (node: N, id: string) => void
  onToggle: (id: string) => void
  onExpand?: (id: string) => void
  onCollapse?: (id: string) => void
  onLoadMore: (parentId: string | null) => void
  onRetry?: (parentId: string | null) => void
  renderNode: (node: N) => React.ReactNode
  rowHeight?: number
  height?: number | string
  className?: string
}

/**
 * Accessible virtualized tree (WAI-ARIA tree pattern): role=tree/treeitem, roving tabindex,
 * Up/Down/Home/End move focus, Right expands or enters, Left collapses or goes to the parent, Enter/Space selects.
 */
export function VirtualTree<N>({
  rows, ariaLabel, selectedId, onSelect, onToggle, onExpand, onCollapse, onLoadMore, onRetry, renderNode, rowHeight = 28, height = '100%', className,
}: VirtualTreeProps<N>) {
  const parentRef = React.useRef<HTMLDivElement>(null)
  const [focusId, setFocusId] = React.useState<string | null>(null)
  const virt = useVirtualizer({
    count: rows.length, getScrollElement: () => parentRef.current, estimateSize: () => rowHeight, overscan: 12,
    initialRect: { width: 400, height: 600 },
  })

  const nodeRows = React.useMemo(() => rows.filter((r): r is Extract<TreeRow<N>, { kind: 'node' }> => r.kind === 'node'), [rows])
  const effectiveFocus = focusId && nodeRows.some((r) => r.id === focusId) ? focusId : (selectedId && nodeRows.some((r) => r.id === selectedId) ? selectedId : (nodeRows[0]?.id ?? null))

  const focusRow = React.useCallback((id: string) => {
    setFocusId(id)
    const idx = rows.findIndex((r) => r.kind === 'node' && r.id === id)
    if (idx >= 0) virt.scrollToIndex(idx, { align: 'auto' })
    requestAnimationFrame(() => {
      const els = parentRef.current?.querySelectorAll<HTMLElement>('[data-tree-id]')
      if (els) Array.from(els).find((el) => el.dataset.treeId === id)?.focus()
    })
  }, [rows, virt])

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!effectiveFocus) return
    const i = nodeRows.findIndex((r) => r.id === effectiveFocus)
    const cur = nodeRows[i]
    if (!cur) return
    let handled = true
    switch (e.key) {
      case 'ArrowDown': if (i < nodeRows.length - 1) focusRow(nodeRows[i + 1].id); break
      case 'ArrowUp': if (i > 0) focusRow(nodeRows[i - 1].id); break
      case 'Home': focusRow(nodeRows[0].id); break
      case 'End': focusRow(nodeRows[nodeRows.length - 1].id); break
      case 'ArrowRight':
        if (cur.expandable && !cur.expanded) (onExpand ?? onToggle)(cur.id)
        else if (cur.expanded && nodeRows[i + 1]?.level === cur.level + 1) focusRow(nodeRows[i + 1].id)
        break
      case 'ArrowLeft':
        if (cur.expanded) (onCollapse ?? onToggle)(cur.id)
        else if (cur.parentId) focusRow(cur.parentId)
        break
      case 'Enter':
      case ' ': onSelect(cur.node, cur.id); break
      default: handled = false
    }
    if (handled) e.preventDefault()
  }

  return (
    <div ref={parentRef} className={cn('relative overflow-auto', className)} style={{ height }}>
      <div role="tree" aria-label={ariaLabel} onKeyDown={onKeyDown} style={{ height: virt.getTotalSize(), position: 'relative', minWidth: '100%', width: 'max-content' }}>
        {virt.getVirtualItems().map((vi) => {
          const row = rows[vi.index]
          const style: React.CSSProperties = { position: 'absolute', top: 0, left: 0, minWidth: '100%', height: rowHeight, transform: `translateY(${vi.start}px)`, paddingLeft: 6 + (row.level - 1) * 14 }
          if (row.kind === 'loading') return <div key={row.key} role="none" style={style} className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="h-3 w-3 animate-spin" /> Loading…</div>
          if (row.kind === 'error') {
            return (
              <div key={row.key} role="none" style={style} className="flex items-center gap-2 text-xs text-destructive">
                <span className="truncate">{row.message}</span>
                {onRetry && <button type="button" className="underline" onClick={() => onRetry(row.parentId)}>Retry</button>}
              </div>
            )
          }
          if (row.kind === 'more') {
            return (
              <div key={row.key} role="none" style={style} className="flex items-center">
                <button type="button" disabled={row.loading} className="rounded px-2 py-0.5 text-xs text-primary hover:bg-accent disabled:opacity-60" onClick={() => onLoadMore(row.parentId)}>
                  {row.loading ? 'Loading…' : 'Load more…'}
                </button>
              </div>
            )
          }
          const selected = row.id === selectedId
          return (
            <div
              key={row.key}
              role="treeitem"
              data-tree-id={row.id}
              aria-level={row.level}
              aria-posinset={row.posInSet}
              aria-setsize={row.setSize}
              aria-expanded={row.expandable ? row.expanded : undefined}
              aria-selected={selected}
              tabIndex={row.id === effectiveFocus ? 0 : -1}
              style={style}
              className={cn('flex cursor-pointer select-none items-center gap-1 whitespace-nowrap rounded-sm pr-2 text-sm', selected ? 'bg-accent text-accent-foreground' : 'hover:bg-accent/50', 'focus-visible:ring-inset')}
              onFocus={() => setFocusId(row.id)}
              onClick={() => { setFocusId(row.id); onSelect(row.node, row.id) }}
            >
              {row.expandable ? (
                <button type="button" tabIndex={-1} aria-hidden="true" className="rounded p-0.5 hover:bg-muted" onClick={(e) => { e.stopPropagation(); onToggle(row.id) }}>
                  {row.expanded ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                </button>
              ) : <span className="inline-block w-[22px]" />}
              {renderNode(row.node)}
            </div>
          )
        })}
      </div>
    </div>
  )
}
