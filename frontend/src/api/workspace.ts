import { apiUrl, del, get, patch, post, put } from './client'
import type {
  AdminSettings, AdminUser, AlertChannel, AlertDelivery, AlertRule, AuditEntry, ConfigDocument, GoldenCompareResult, GoldenItem, Investigation,
  InvestigationInput, Job, Page, ReportInput,
} from './types'

const t = (ref: string) => `/tables/${encodeURIComponent(ref)}`

export const jobsApi = {
  get: (id: string) => get<Job>(`/jobs/${encodeURIComponent(id)}`),
  cancel: (id: string) => post<{ cancel_requested: boolean }>(`/jobs/${encodeURIComponent(id)}/cancel`),
  eventsUrl: (id: string) => apiUrl(`/jobs/${encodeURIComponent(id)}/events`),
  artifactUrl: (name: string) => apiUrl(`/artifacts/${encodeURIComponent(name)}`),
}

export const reportsApi = {
  create: (ref: string, body: ReportInput) => post<{ job_id: string }>(`${t(ref)}/reports`, body),
  zip: (ref: string, include_diagnostics: boolean) => post<{ job_id: string }>(`${t(ref)}/export/zip`, undefined, { include_diagnostics }),
  url: (ref: string, kind: 'files.csv' | 'snapshots.csv' | 'metadata.json' | 'diagnostics.json') => apiUrl(`${t(ref)}/export/${kind}`),
  diffUrl: (ref: string, from_id: string, to_id: string) => apiUrl(`${t(ref)}/export/diff.json`, { from_id, to_id }),
  golden: (ref: string, name?: string, include_diagnostics = false) => post<Record<string, unknown>>(`${t(ref)}/golden`, undefined, { name, include_diagnostics }),
  goldenCompare: (ref: string, body: { golden?: Record<string, unknown>; name?: string; tolerance: number; include_diagnostics: boolean }) =>
    post<GoldenCompareResult>(`${t(ref)}/golden/compare`, body),
  goldens: () => get<{ items: GoldenItem[] }>('/golden'),
}

export const investigationsApi = {
  list: (table_ref?: string) => get<{ items: Investigation[] }>('/investigations', { table_ref }),
  get: (id: number) => get<Investigation>(`/investigations/${id}`),
  create: (b: InvestigationInput) => post<Investigation>('/investigations', b),
  update: (id: number, b: InvestigationInput) => put<Investigation>(`/investigations/${id}`, b),
  remove: (id: number) => del(`/investigations/${id}`),
}

export const alertsApi = {
  channels: () => get<{ items: AlertChannel[] }>('/alerts/channels'),
  createChannel: (b: { name: string; kind: string; url: string; enabled: boolean }) => post<{ id: number }>('/alerts/channels', b),
  deleteChannel: (id: number) => del(`/alerts/channels/${id}`),
  rules: () => get<{ items: AlertRule[] }>('/alerts/rules'),
  createRule: (b: Omit<AlertRule, 'id' | 'last_run_at'>) => post<{ id: number }>('/alerts/rules', b),
  deleteRule: (id: number) => del(`/alerts/rules/${id}`),
  runRule: (id: number, test: boolean) => post<Record<string, unknown>>(`/alerts/rules/${id}/run`, undefined, { test }),
  deliveries: (offset = 0, limit = 50) => get<Page<AlertDelivery>>('/alerts/deliveries', { offset, limit }),
}

export const adminApi = {
  createUser: (b: { username: string; password: string; role: string; display_name?: string; email?: string }) => post<AdminUser>('/admin/users', b),
  patchUser: (id: number, b: { role?: string; is_active?: boolean; password?: string; display_name?: string }) => patch<AdminUser>(`/admin/users/${id}`, b),
  settings: () => get<AdminSettings>('/admin/settings'),
  saveSettings: (b: Record<string, unknown>) => put<AdminSettings>('/admin/settings', b),
  audit: (o: { action?: string; username?: string; offset?: number; limit?: number }) => get<Page<AuditEntry>>('/admin/audit', o),
  prune: () => post<{ deleted: number; cutoff: string }>('/admin/audit/prune'),
  doc: (name: string) => get<ConfigDocument>(`/admin/config-documents/${encodeURIComponent(name)}`),
  saveDoc: (name: string, text: string) => put<{ name: string; source: string }>(`/admin/config-documents/${encodeURIComponent(name)}`, { text }),
  deleteDoc: (name: string) => del(`/admin/config-documents/${encodeURIComponent(name)}`),
}
