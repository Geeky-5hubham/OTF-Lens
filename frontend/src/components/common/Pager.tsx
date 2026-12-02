import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/input'
import { formatNumber } from '@/lib/utils'

/** Server-side pagination controls (offset/limit). */
export function Pager({
  offset, limit, total, onChange, onLimitChange, limits = [25, 50, 100, 200], loading,
}: {
  offset: number
  limit: number
  total: number
  onChange: (offset: number) => void
  onLimitChange?: (limit: number) => void
  limits?: number[]
  loading?: boolean
}) {
  const from = total === 0 ? 0 : offset + 1
  const to = Math.min(total, offset + limit)
  const last = Math.max(0, Math.floor((total - 1) / limit) * limit)
  return (
    <nav aria-label="Pagination" className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <span aria-live="polite">{loading ? 'Loading…' : `${formatNumber(from)}–${formatNumber(to)} of ${formatNumber(total)}`}</span>
      <div className="flex items-center gap-1">
        {onLimitChange && (
          <Select aria-label="Rows per page" className="mr-2 h-7 w-20 text-xs" value={limit} onChange={(e) => onLimitChange(Number(e.target.value))}>
            {limits.map((l) => <option key={l} value={l}>{l} / page</option>)}
          </Select>
        )}
        <Button size="icon" variant="outline" aria-label="First page" disabled={offset <= 0} onClick={() => onChange(0)}><ChevronsLeft className="h-4 w-4" /></Button>
        <Button size="icon" variant="outline" aria-label="Previous page" disabled={offset <= 0} onClick={() => onChange(Math.max(0, offset - limit))}><ChevronLeft className="h-4 w-4" /></Button>
        <Button size="icon" variant="outline" aria-label="Next page" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)}><ChevronRight className="h-4 w-4" /></Button>
        <Button size="icon" variant="outline" aria-label="Last page" disabled={offset + limit >= total} onClick={() => onChange(last)}><ChevronsRight className="h-4 w-4" /></Button>
      </div>
    </nav>
  )
}
