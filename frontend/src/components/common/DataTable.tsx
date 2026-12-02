/* eslint-disable @typescript-eslint/no-explicit-any */
import * as React from 'react'
import {
  flexRender, getCoreRowModel, useReactTable, type ColumnDef, type ColumnOrderState, type Table as TanTable, type VisibilityState,
} from '@tanstack/react-table'
import { useVirtualizer } from '@tanstack/react-virtual'
import { ArrowDown, ArrowDown01, ArrowUp, Columns3 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/tabs'
import { DropdownMenu, DropdownMenuContent, DropdownMenuLabel, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { cn } from '@/lib/utils'
import { LoadingBlock } from './feedback'

/** Column definition with optional server-side sort key and cell class. */
export type Col<T> = ColumnDef<T, any> & { sortKey?: string; className?: string; label?: string }

export interface DataTableProps<T> {
  columns: Col<T>[]
  data: T[]
  caption: string
  height?: number | string
  rowHeight?: number
  loading?: boolean
  empty?: React.ReactNode
  sort?: { key: string; desc: boolean }
  onSortChange?: (key: string, desc: boolean) => void
  onRowClick?: (row: T) => void
  getRowId?: (row: T, index: number) => string
  selectedId?: string | null
  columnVisibility?: VisibilityState
  onColumnVisibilityChange?: (v: VisibilityState) => void
  columnOrder?: ColumnOrderState
  onColumnOrderChange?: (o: ColumnOrderState) => void
  toolbar?: React.ReactNode
  columnChooser?: boolean
}

export function ColumnChooser<T>({ table, onOrder }: { table: TanTable<T>; onOrder: (o: ColumnOrderState) => void }) {
  const cols = table.getAllLeafColumns()
  const move = (id: string, dir: -1 | 1) => {
    const order = cols.map((c) => c.id)
    const i = order.indexOf(id)
    const j = i + dir
    if (j < 0 || j >= order.length) return
    ;[order[i], order[j]] = [order[j], order[i]]
    onOrder(order)
  }
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" aria-label="Choose columns"><Columns3 className="h-3.5 w-3.5" /> Columns</Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64 p-2">
        <DropdownMenuLabel>Visible columns & order</DropdownMenuLabel>
        <ul className="max-h-72 overflow-auto">
          {cols.map((c, i) => (
            <li key={c.id} className="flex items-center gap-2 rounded px-1 py-1 hover:bg-accent">
              <Checkbox checked={c.getIsVisible()} onCheckedChange={(v) => c.toggleVisibility(v === true)} aria-label={`Show ${c.id}`} />
              <span className="flex-1 truncate text-xs">{(c.columnDef as Col<T>).label ?? (typeof c.columnDef.header === 'string' ? c.columnDef.header : c.id)}</span>
              <Button variant="ghost" size="icon-sm" aria-label={`Move ${c.id} up`} disabled={i === 0} onClick={() => move(c.id, -1)}><ArrowUp className="h-3 w-3" /></Button>
              <Button variant="ghost" size="icon-sm" aria-label={`Move ${c.id} down`} disabled={i === cols.length - 1} onClick={() => move(c.id, 1)}><ArrowDown className="h-3 w-3" /></Button>
            </li>
          ))}
        </ul>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/**
 * TanStack Table + TanStack Virtual: only the visible rows are in the DOM, and sorting is delegated to the server
 * (the parent owns sort state and refetches).
 */
export function DataTable<T>({
  columns, data, caption, height = 460, rowHeight = 34, loading, empty, sort, onSortChange, onRowClick, getRowId, selectedId,
  columnVisibility, onColumnVisibilityChange, columnOrder, onColumnOrderChange, toolbar, columnChooser,
}: DataTableProps<T>) {
  const [vis, setVis] = React.useState<VisibilityState>({})
  const [order, setOrder] = React.useState<ColumnOrderState>([])
  const table = useReactTable({
    data, columns, getCoreRowModel: getCoreRowModel(), getRowId,
    state: { columnVisibility: columnVisibility ?? vis, columnOrder: columnOrder ?? order },
    onColumnVisibilityChange: (u) => {
      const next = typeof u === 'function' ? u(columnVisibility ?? vis) : u
      if (onColumnVisibilityChange) onColumnVisibilityChange(next)
      else setVis(next)
    },
    onColumnOrderChange: (u) => {
      const next = typeof u === 'function' ? u(columnOrder ?? order) : u
      if (onColumnOrderChange) onColumnOrderChange(next)
      else setOrder(next)
    },
  })
  const rows = table.getRowModel().rows
  const parentRef = React.useRef<HTMLDivElement>(null)
  const virt = useVirtualizer({
    count: rows.length, getScrollElement: () => parentRef.current, estimateSize: () => rowHeight, overscan: 12,
    initialRect: { width: 1000, height: typeof height === 'number' ? height : 480 },
  })
  const items = virt.getVirtualItems()
  const padTop = items.length ? items[0].start : 0
  const padBottom = items.length ? virt.getTotalSize() - items[items.length - 1].end : 0
  const colCount = table.getVisibleLeafColumns().length

  return (
    <div className="space-y-2">
      {(toolbar || columnChooser) && (
        <div className="flex flex-wrap items-center justify-end gap-2">
          {toolbar}
          {columnChooser && <ColumnChooser table={table} onOrder={(o) => { if (onColumnOrderChange) onColumnOrderChange(o); else setOrder(o) }} />}
        </div>
      )}
      <div ref={parentRef} className="relative overflow-auto rounded-md border bg-card" style={{ height, maxHeight: '75vh' }} tabIndex={0} aria-label={`${caption} (scrollable)`}>
        <table className="w-full border-collapse text-left text-xs" aria-label={caption} aria-rowcount={rows.length}>
          <thead className="sticky top-0 z-10 bg-muted">
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id}>
                {hg.headers.map((h) => {
                  const def = h.column.columnDef as Col<T>
                  const sortable = !!def.sortKey && !!onSortChange
                  const active = sortable && sort?.key === def.sortKey
                  return (
                    <th
                      key={h.id}
                      scope="col"
                      aria-sort={active ? (sort!.desc ? 'descending' : 'ascending') : undefined}
                      className={cn('whitespace-nowrap border-b px-2 py-2 font-semibold text-muted-foreground', def.className)}
                      style={h.column.columnDef.size ? { width: h.column.columnDef.size } : undefined}
                    >
                      {h.isPlaceholder ? null : sortable ? (
                        <button type="button" className="inline-flex items-center gap-1 hover:text-foreground" onClick={() => onSortChange!(def.sortKey!, active ? !sort!.desc : false)}>
                          {flexRender(def.header, h.getContext())}
                          {active ? (sort!.desc ? <ArrowDown className="h-3 w-3" /> : <ArrowUp className="h-3 w-3" />) : <ArrowDown01 className="h-3 w-3 opacity-30" />}
                        </button>
                      ) : flexRender(def.header, h.getContext())}
                    </th>
                  )
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {padTop > 0 && <tr aria-hidden><td colSpan={colCount} style={{ height: padTop, padding: 0 }} /></tr>}
            {items.map((vi) => {
              const row = rows[vi.index]
              const selected = selectedId != null && row.id === selectedId
              return (
                <tr
                  key={row.id}
                  data-index={vi.index}
                  aria-rowindex={vi.index + 2}
                  aria-selected={selected || undefined}
                  className={cn('border-b last:border-0', onRowClick && 'cursor-pointer hover:bg-accent/60', selected && 'bg-accent')}
                  style={{ height: rowHeight }}
                  onClick={onRowClick ? () => onRowClick(row.original) : undefined}
                  onKeyDown={onRowClick ? (e) => { if (e.key === 'Enter') onRowClick(row.original) } : undefined}
                  tabIndex={onRowClick ? 0 : undefined}
                >
                  {row.getVisibleCells().map((cell) => (
                    <td key={cell.id} className={cn('max-w-[28rem] truncate px-2 align-middle', (cell.column.columnDef as Col<T>).className)}>
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  ))}
                </tr>
              )
            })}
            {padBottom > 0 && <tr aria-hidden><td colSpan={colCount} style={{ height: padBottom, padding: 0 }} /></tr>}
          </tbody>
        </table>
        {loading && rows.length === 0 && <div className="p-3"><LoadingBlock rows={5} /></div>}
        {!loading && rows.length === 0 && <div className="p-8 text-center text-sm text-muted-foreground">{empty ?? 'No rows'}</div>}
      </div>
    </div>
  )
}
