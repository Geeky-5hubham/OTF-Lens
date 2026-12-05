import { apiUrl, get, post, type Query } from './client'
import type {
  CommitActivity, CompactionPlan, DdlInput, DdlResult, DeleteImpact, LegacyEmptyDeleteImpact, DiagnosticsHistoryItem, DiagnosticsReport, FileAnalytics, Growth, MetadataDiff,
  Predicate, RetentionCompare, RetentionPlan, RetentionRules, RuleSet, ScanPlan, SnapshotDiff, SqlEngines, SqlResult, TableComparison, TdCompatibility,
  TdInsights, TeradataReleases,
} from './types'

const t = (ref: string) => `/tables/${encodeURIComponent(ref)}`

export const diagnosticsApi = {
  run: (ref: string, o: { snapshot_id?: string | null; include_storage?: boolean } = {}) =>
    post<{ job_id: string }>(`${t(ref)}/diagnostics`, { snapshot_id: o.snapshot_id ?? null, include_storage: o.include_storage ?? true, background: true }),
  latest: (ref: string) => get<DiagnosticsReport>(`${t(ref)}/diagnostics/latest`),
  history: (ref: string, limit = 50) => get<{ items: DiagnosticsHistoryItem[] }>(`${t(ref)}/diagnostics/history`, { limit }),
}

export interface AnalyticsFilters { snapshot_id?: string; date_from_ms?: number; date_to_ms?: number; partition?: string; file_format?: string; content_type?: string }
export const analyticsApi = {
  files: (ref: string, f: AnalyticsFilters) => get<FileAnalytics>(`${t(ref)}/analytics/files`, f as Query),
  growth: (ref: string) => get<Growth>(`${t(ref)}/analytics/growth`),
  commits: (ref: string, unit: 'day' | 'hour', date_from_ms?: number, date_to_ms?: number) => get<CommitActivity>(`${t(ref)}/analytics/commits`, { unit, date_from_ms, date_to_ms }),
}

export const plannersApi = {
  scan: (ref: string, predicates: Predicate[], snapshot_id?: string | null) => post<ScanPlan>(`${t(ref)}/planners/scan`, { predicates, snapshot_id: snapshot_id ?? null }),
  retention: (ref: string, rules: RetentionRules) => post<RetentionPlan>(`${t(ref)}/planners/retention`, rules),
  ruleSets: (ref: string) => get<{ items: RuleSet[] }>(`${t(ref)}/planners/retention/rule-sets`),
  saveRuleSet: (ref: string, name: string, rules: RetentionRules) => post<RuleSet>(`${t(ref)}/planners/retention/rule-sets`, { name, rules }),
  compareRuleSets: (ref: string, a: number, b: number) => post<RetentionCompare>(`${t(ref)}/planners/retention/compare`, undefined, { a, b }),
  compaction: (ref: string, body: { target_bytes?: number; min_input_files: number; snapshot_id?: string | null }) => post<CompactionPlan>(`${t(ref)}/planners/compaction`, body),
  deleteImpact: (ref: string, snapshot_id?: string, limit = 100) => get<DeleteImpact | LegacyEmptyDeleteImpact>(`${t(ref)}/planners/delete-impact`, { snapshot_id, limit }),
}

export const diffApi = {
  snapshots: (ref: string, from_id: string, to_id: string, limit = 500) => get<SnapshotDiff>(`${t(ref)}/diff/snapshots`, { from_id, to_id, limit }),
  snapshotsExportUrl: (ref: string, from_id: string, to_id: string) => apiUrl(`${t(ref)}/export/diff.json`, { from_id, to_id }),
  metadata: (ref: string, from_location: string, to_location: string) => get<MetadataDiff>(`${t(ref)}/diff/metadata`, { from_location, to_location }),
  tables: (table_refs: string[]) => post<TableComparison>('/compare/tables', { table_refs }),
}

export const teradataApi = {
  releases: () => get<TeradataReleases>('/teradata/releases'),
  compatibility: (ref: string, release: string[]) => get<TdCompatibility>(`${t(ref)}/teradata/compatibility`, { release }),
  insights: (ref: string, release: string[]) => get<TdInsights>(`${t(ref)}/teradata/insights`, { release }),
  ddl: (body: DdlInput) => post<DdlResult>('/teradata/ddl', body),
}

export const sqlApi = {
  engines: () => get<SqlEngines>('/sql/engines'),
  generate: (ref: string, engine: string, o: { snapshot_id?: string; catalog?: string; feature?: string[] } = {}) => get<SqlResult>(`${t(ref)}/sql`, { engine, ...o }),
}
