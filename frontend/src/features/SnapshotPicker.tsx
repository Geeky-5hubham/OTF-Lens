import { useQuery } from '@tanstack/react-query'
import { GitBranch } from 'lucide-react'
import { tablesApi } from '@/api'
import { Select } from '@/components/ui/input'
import { formatTs } from '@/lib/utils'
import { useSelectedSnapshot } from '@/stores'

export const SNAPSHOT_PICKER_LIMIT = 200

export function useSnapshotOptions(tableRef: string) {
  return useQuery({ queryKey: ['table', tableRef, 'snapshots', 'options'], queryFn: () => tablesApi.snapshots(tableRef, 0, SNAPSHOT_PICKER_LIMIT) })
}

/** Global per-table snapshot selector. The value lives in the selection store and drives every dependent panel. */
export function SnapshotPicker({ tableRef, className, label = 'Snapshot' }: { tableRef: string; className?: string; label?: string }) {
  const [selected, setSelected] = useSelectedSnapshot(tableRef)
  const q = useSnapshotOptions(tableRef)
  const items = q.data?.items ?? []
  const known = selected === null || items.some((s) => s.version_id === selected)
  return (
    <label className={className}>
      <span className="sr-only">{label}</span>
      <div className="flex items-center gap-1.5">
        <GitBranch className="h-3.5 w-3.5 text-muted-foreground" aria-hidden />
        <Select aria-label={label} className="h-8 w-60 text-xs" value={selected ?? ''} onChange={(e) => setSelected(e.target.value || null)} disabled={q.isPending}>
          <option value="">Current {label.toLowerCase()} (default)</option>
          {!known && selected && <option value={selected}>{selected} (selected)</option>}
          {items.map((s) => (
            <option key={s.version_id} value={s.version_id}>
              {s.version_id} · {s.operation ?? '?'} · {formatTs(s.timestamp_ms).slice(0, 16)}{s.is_current ? ' · current' : ''}{s.refs.length ? ` · ${s.refs.join(',')}` : ''}
            </option>
          ))}
        </Select>
      </div>
    </label>
  )
}
