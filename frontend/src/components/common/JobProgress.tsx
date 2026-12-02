import { Loader2, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/card'
import { cancelJob } from '@/lib/jobs'
import { useJobStore } from '@/stores'

/** Live progress for a tracked background job (SSE/polling feeds the job store). */
export function JobProgress({ jobId, label, onCancel }: { jobId: string; label: string; onCancel?: () => void }) {
  const job = useJobStore((s) => s.jobs[jobId])
  if (!job) return null
  const running = job.status === 'queued' || job.status === 'running'
  return (
    <div className="space-y-1.5 rounded-md border bg-card p-3 text-sm" role="status" aria-live="polite" data-testid="job-progress">
      <div className="flex items-center gap-2">
        {running && <Loader2 className="h-4 w-4 animate-spin text-primary" aria-hidden />}
        <span className="font-medium">{label}</span>
        <span className="ml-auto text-xs capitalize text-muted-foreground">{job.status}</span>
        {running && <Button size="xs" variant="outline" onClick={() => { void cancelJob(jobId); onCancel?.() }}><X className="h-3 w-3" /> Cancel</Button>}
      </div>
      <Progress value={job.status === 'completed' ? 1 : job.progress} label={`${label} progress`} />
      <p className="text-xs text-muted-foreground">{job.error ?? job.message ?? (running ? 'Working…' : '')}</p>
    </div>
  )
}
