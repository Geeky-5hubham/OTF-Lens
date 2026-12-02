import { ApiError, jobsApi } from '@/api'
import type { Job } from '@/api/types'
import { notify, useJobStore } from '@/stores'

const TERMINAL = new Set(['completed', 'failed', 'cancelled'])
const running = new Map<string, Promise<Job>>()

function apply(job: Job) {
  useJobStore.getState().upsert({
    id: job.id, kind: job.kind, status: job.status, progress: job.progress, message: job.message, error: job.error, result: job.result,
  })
}

function subscribe(id: string): Promise<Job> {
  return new Promise<Job>((resolve) => {
    let done = false
    const finish = (job: Job) => {
      if (done) return
      done = true
      resolve(job)
    }
    const poll = async () => {
      while (!done) {
        try {
          const job = await jobsApi.get(id)
          apply(job)
          if (TERMINAL.has(job.status)) return finish(job)
        } catch (e) {
          const failed: Job = {
            id, kind: 'job', status: 'failed', progress: 0, message: null, result: null, created_at: null, started_at: null, finished_at: null, cancel_requested: false,
            error: e instanceof Error ? e.message : 'Lost contact with the job',
          }
          apply(failed)
          return finish(failed)
        }
        await new Promise((r) => setTimeout(r, 1000))
      }
    }
    if (typeof EventSource === 'undefined') {
      void poll()
      return
    }
    const es = new EventSource(jobsApi.eventsUrl(id), { withCredentials: true })
    es.addEventListener('progress', (ev) => {
      const job = JSON.parse((ev as MessageEvent<string>).data) as Job
      apply(job)
      if (TERMINAL.has(job.status)) {
        es.close()
        finish(job)
      }
    })
    es.onerror = () => {
      es.close()
      if (!done) void poll()
    }
  })
}

/**
 * Registers a job in the tray and follows it (SSE with polling fallback) until it ends.
 * Resolves with the final job; never rejects.
 */
export function trackJob(id: string, meta: { kind: string; label: string; tableRef?: string; silent?: boolean }): Promise<Job> {
  useJobStore.getState().upsert({ id, kind: meta.kind, label: meta.label, tableRef: meta.tableRef, status: 'queued', progress: 0, dismissed: false, createdAt: Date.now() })
  const existing = running.get(id)
  if (existing) return existing
  const p = subscribe(id).then((job) => {
    running.delete(id)
    if (!meta.silent) {
      if (job.status === 'completed') notify.success(`${meta.label} finished`, job.message)
      else if (job.status === 'cancelled') notify.warning(`${meta.label} cancelled`)
      else notify.error(`${meta.label} failed`, job.error)
    }
    return job
  })
  running.set(id, p)
  return p
}

export async function cancelJob(id: string): Promise<void> {
  try {
    await jobsApi.cancel(id)
    notify.info('Cancellation requested')
  } catch (e) {
    notify.error('Could not cancel job', e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ''}` : undefined)
  }
}
