import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { tablesApi } from '@/api'
import type { Json } from '@/api/types'
import { Button } from '@/components/ui/button'
import { EmptyState, ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { JsonViewer } from '@/components/json/JsonViewer'
import { nodeTitle, parseNodeId } from './nodes'

const LIMITS = [200, 1000, 5000]

/** Right pane: raw / decoded JSON behind the selected node (GET /raw). */
export function RawInspector({ tableRef, nodeId, loadedAt }: { tableRef: string; nodeId: string | null; loadedAt?: number }) {
  const [li, setLi] = React.useState(0)
  React.useEffect(() => setLi(0), [nodeId])
  const limit = LIMITS[li]
  const q = useQuery({
    queryKey: ['table', tableRef, 'raw', nodeId, limit, loadedAt],
    queryFn: () => tablesApi.raw(tableRef, nodeId!, limit),
    enabled: !!nodeId,
    placeholderData: (p) => p,
  })
  if (!nodeId) return <EmptyState title="Nothing selected" description="Select a node in the tree to inspect its raw JSON." className="m-3" />
  if (q.isPending) return <div className="p-3"><LoadingBlock rows={6} /></div>
  if (q.isError) return <div className="p-3"><ErrorPanel error={q.error} onRetry={() => void q.refetch()} /></div>
  const content = q.data.content as Json
  const rec = content && typeof content === 'object' && !Array.isArray(content) ? (content as Record<string, Json>) : null
  const truncated = rec && typeof rec.record_count === 'number' && typeof rec.records_shown === 'number' && rec.records_shown < rec.record_count
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b px-2 py-1 text-xs"><span className="font-medium">{q.data.kind}</span><span className="truncate text-muted-foreground">{nodeTitle(parseNodeId(nodeId))}</span></div>
      {truncated && (
        <div className="flex items-center gap-2 border-b bg-warning/10 px-2 py-1 text-xs">
          Showing {String(rec.records_shown)} of {String(rec.record_count)} records.
          {li < LIMITS.length - 1 && <Button size="xs" variant="outline" onClick={() => setLi(li + 1)}>Load up to {LIMITS[li + 1]}</Button>}
        </div>
      )}
      <div className="min-h-0 flex-1"><JsonViewer value={content} title={`Raw JSON · ${nodeId}`} source={q.data.source} filename={`${nodeId.replace(/[^a-z0-9._-]+/gi, '_').slice(0, 60)}.json`} /></div>
    </div>
  )
}
