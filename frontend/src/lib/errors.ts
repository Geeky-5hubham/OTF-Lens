import { errorMessage } from '@/api/client'
import { notify } from '@/stores'

export function toastApiError(e: unknown, title = 'Request failed'): void {
  const m = errorMessage(e)
  notify.error(`${title}: ${m.title}`, [m.hint, m.correlationId ? `Reference ${m.correlationId}` : null].filter(Boolean).join(' · ') || null)
}
