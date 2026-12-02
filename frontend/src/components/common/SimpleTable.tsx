import * as React from 'react'
import { cn } from '@/lib/utils'

export interface SimpleColumn<T> { key: string; header: React.ReactNode; cell: (row: T, index: number) => React.ReactNode; className?: string; align?: 'left' | 'right' }

/** Plain table for small, already-bounded lists (use DataTable for anything that can grow). */
export function SimpleTable<T>({ columns, rows, caption, rowKey, empty, onRowClick, dense }: {
  columns: SimpleColumn<T>[]
  rows: T[]
  caption: string
  rowKey: (row: T, index: number) => string | number
  empty?: React.ReactNode
  onRowClick?: (row: T) => void
  dense?: boolean
}) {
  if (rows.length === 0) return <p className="py-4 text-center text-sm text-muted-foreground">{empty ?? 'Nothing to show.'}</p>
  return (
    <div className="overflow-auto rounded-md border">
      <table className="w-full border-collapse text-xs" aria-label={caption}>
        <thead className="bg-muted">
          <tr>{columns.map((c) => <th key={c.key} scope="col" className={cn('whitespace-nowrap px-2 py-1.5 text-left font-semibold text-muted-foreground', c.align === 'right' && 'text-right', c.className)}>{c.header}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={rowKey(r, i)} className={cn('border-t', onRowClick && 'cursor-pointer hover:bg-accent/60')} onClick={onRowClick ? () => onRowClick(r) : undefined}>
              {columns.map((c) => <td key={c.key} className={cn(dense ? 'px-2 py-1' : 'px-2 py-1.5', 'align-top', c.align === 'right' && 'text-right tabular-nums', c.className)}>{c.cell(r, i)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
