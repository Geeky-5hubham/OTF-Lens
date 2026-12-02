import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Database, HardDrive, ScanSearch } from 'lucide-react'
import { storageApi } from '@/api'
import type { StorageSummary } from '@/api/types'
import { Button } from '@/components/ui/button'
import { EmptyState, ErrorPanel, LoadingBlock } from '@/components/common/feedback'
import { JobProgress } from '@/components/common/JobProgress'
import { trackJob } from '@/lib/jobs'
import { toastApiError } from '@/lib/errors'
import { usePermission, useJobStore } from '@/stores'

export const storageKey = (ref: string) => ['table', ref, 'storage'] as const

export function useStorageScan(tableRef: string) {
  const qc = useQueryClient()
  const [jobId, setJobId] = React.useState<string | null>(null)
  const scan = useMutation({
    mutationFn: () => storageApi.scan(tableRef),
    onSuccess: async ({ job_id }) => {
      setJobId(job_id)
      const job = await trackJob(job_id, { kind: 'storage_scan', label: 'Storage scan', tableRef })
      if (job.status === 'completed') await qc.invalidateQueries({ queryKey: storageKey(tableRef) })
    },
    onError: (e) => toastApiError(e, 'Could not start storage scan'),
  })
  const metadataOnly = useMutation({
    mutationFn: () => storageApi.summary(tableRef, 'metadata'),
    onSuccess: () => qc.invalidateQueries({ queryKey: storageKey(tableRef) }),
    onError: (e) => toastApiError(e, 'Metadata-only build failed'),
  })
  return { scan, metadataOnly, jobId }
}

/** Shows scan options until the storage comparison exists, then renders children with the summary. */
export function StorageGate({ tableRef, children, compact }: { tableRef: string; children: (s: StorageSummary) => React.ReactNode; compact?: boolean }) {
  const canRun = usePermission('jobs:run')
  const q = useQuery({ queryKey: [...storageKey(tableRef), 'summary'], queryFn: () => storageApi.summary(tableRef) })
  const { scan, metadataOnly, jobId } = useStorageScan(tableRef)
  const status = useJobStore((s) => (jobId ? s.jobs[jobId]?.status : undefined))
  if (q.isPending) return <LoadingBlock rows={3} />
  if (q.isError) return <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />
  if (q.data.ready) return <>{children(q.data)}</>
  const running = scan.isPending || status === 'queued' || status === 'running'
  return (
    <div className="space-y-3">
      <EmptyState className={compact ? 'p-4' : undefined} icon={<HardDrive className="h-8 w-8" />} title="Storage has not been scanned yet"
        description={<>The storage comparison needs a one-time scan: <b>Scan storage</b> lists the table's folder and compares it with metadata (finds orphans and missing files). <b>Metadata-only</b> builds the tree from metadata without listing storage (no orphan detection).</>}
        action={
          <div className="flex flex-wrap justify-center gap-2">
            <Button onClick={() => scan.mutate()} disabled={!canRun || running} loading={scan.isPending}><ScanSearch className="h-4 w-4" /> Scan storage</Button>
            <Button variant="outline" onClick={() => metadataOnly.mutate()} loading={metadataOnly.isPending}><Database className="h-4 w-4" /> Metadata-only (no listing)</Button>
          </div>
        } />
      {!canRun && <p className="text-center text-xs text-muted-foreground">Your role cannot start scan jobs; use the metadata-only option.</p>}
      {jobId && <JobProgress jobId={jobId} label="Storage scan" onCancel={() => setTimeout(() => void q.refetch(), 1500)} />}
    </div>
  )
}
