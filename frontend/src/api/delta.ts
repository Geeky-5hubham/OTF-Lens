import { get, post } from './client'
import type { TableInfo } from './types'

const d = (ref: string) => `/delta/${encodeURIComponent(ref)}`

export interface DeltaProtocol { min_reader_version: number | null; min_writer_version: number | null; reader_features: string[]; writer_features: string[] }
export interface DeltaFileRows {
  version: string; data_file: string; file_state: string; uri: string
  columns: { name: string; type: string | null; source: 'file' | 'partition' | 'missing' }[]
  rows: Record<string, unknown>[]; row_positions: number[]; deleted?: boolean[]
  offset: number; limit: number; returned: number; total_rows: number | null; rows_in_file: number; deleted_rows: number
  include_deleted: boolean; rows_scanned: number; scan_truncated: boolean
}
export interface DeltaSummary {
  table: TableInfo
  protocol: DeltaProtocol
  column_mapping_mode: string
  partition_columns: string[]
  configuration: Record<string, string>
  retention: { deleted_file_retention_hours: number | null; log_retention_hours: number | null; target_file_bytes: number }
  counters: {
    versions_loaded: number; first_version: number; latest_version: number; data_files: number; total_bytes: number; total_records: number | null
    records_complete: boolean; files_without_row_counts: number; deletion_vector_files: number; deleted_rows_in_vectors: number; tombstones: number; schema_revisions: number
  }
  log: {
    checkpoint_versions: number[]; latest_checkpoint: number | null; commits_since_checkpoint: number | null; history_complete: boolean
    history_note: string | null; loaded_from_checkpoint: number | null
  }
  current_version: { id: string; timestamp_ms: number; operation: string | null }
}

export interface DeltaVersion {
  version_id: string; parent_id: string | null; timestamp_ms: number; operation: string | null; summary: Record<string, string>; schema_id: number | null
  added_files: number | null; removed_files: number | null; added_records: number | null; total_records: number | null; total_bytes: number | null
  total_data_files: number | null; total_delete_files: number | null; refs: string[]; is_current: boolean; is_checkpoint: boolean
}
export interface DeltaPage<T> { items: T[]; total: number; offset: number; limit: number }

export interface DeltaDvDescriptor { storage_type: string; path_or_inline: string; offset: number | null; size_in_bytes: number; cardinality: number; max_row_index: number | null }
export interface DeltaFile {
  path: string; uri: string; size_bytes: number | null; partition: Record<string, string | null>; partition_key?: string; modification_time_ms: number | null
  data_change: boolean; num_records: number | null; logical_records: number | null; version_added: number | null; version_changed: number
  has_deletion_vector: boolean; deleted_rows: number; deleted_ratio: number | null; has_stats: boolean; external: boolean; deletion_vector_error: string | null
  deletion_timestamp_ms?: number; deletion_vector?: DeltaDvDescriptor; stats?: Record<string, unknown> | null
  status?: 'active' | 'removed'; removed_in_version?: number
}
export interface DeltaFilesPage extends DeltaPage<DeltaFile> { version: string }
export interface DeltaGroup { key: string; files: number; bytes: number; records: number; avg: number }
export interface DeltaGroupsPage extends DeltaPage<DeltaGroup> { version: string; grouped_by: string }
export interface DeltaFilesQuery {
  version?: string; path?: string; partition?: string; min_size?: number; max_size?: number; has_deletion_vector?: boolean; has_stats?: boolean
  added_in_version?: number; sort?: string; desc?: boolean; group_by?: string; with_stats?: boolean; status?: 'active' | 'removed' | 'all'; offset?: number; limit?: number
}
export interface DeltaFileDetail {
  path: string; state: 'live' | 'removed' | 'unknown'
  history: { version: number; action: 'add' | 'remove'; timestamp_ms: number | null; operation: string | null; size_bytes: number | null; data_change: boolean | null; deletion_vector: Record<string, unknown> | null }[]
  file?: DeltaFile
  storage?: { exists?: boolean; size_bytes?: number | null; size_matches_log?: boolean | null; mtime_ms?: number | null; error?: string }
}

export interface DeltaFieldChange { field_id: number; change: string; old_name: string | null; new_name: string | null; old_type: string | null; new_type: string | null; version_id: string | null }
export interface DeltaSchemaField { id: number; name: string; type: string; required: boolean; doc: string | null; children: DeltaSchemaField[] }
export interface DeltaSchemaView {
  current_schema_id: number; column_mapping_mode: string; note: string | null; history: DeltaFieldChange[]
  items: { schema_id: number; fields: DeltaSchemaField[]; introduced_in_version: number; partition_columns: string[] }[]
}
export interface DeltaVersionDetail {
  version: DeltaVersion; is_checkpoint: boolean; commit_info: Record<string, unknown>; action_counts: Record<string, number>
  added_files: DeltaFile[]; removed_files: DeltaFile[]; added_total: number; removed_total: number; files_truncated: boolean
  schema_changes: DeltaFieldChange[]; configuration_changes: Record<string, { old: string | null; new: string | null }>
  protocol: Record<string, unknown>; raw_actions: Record<string, unknown>[]; raw_actions_truncated: boolean
}

export interface DeltaDvListItem extends DeltaFile { location: string | null; storage_type: string | null }
export interface DeltaDvList { version: string; files_with_vectors: number; deleted_rows: number; items: DeltaDvListItem[]; truncated: boolean }
export interface DeltaDvInspect {
  path: string; live: boolean; descriptor: DeltaDvDescriptor; num_records: number | null
  decoded?: { cardinality: number; max_position: number | null; ranges: [number, number][]; crc_valid: boolean | null; size_valid: boolean; cardinality_matches: boolean; max_row_index_matches: boolean | null; healthy: boolean }
  error?: { code: string; message: string; hint?: string | null }
}
export interface DeltaDvBytes { version: string; location: string | null; kind: string; size_bytes: number; hex: string; shown_bytes: number; truncated: boolean }
export interface DeltaDvRows { version: string; data_file: string; rows: { position: number; values: Record<string, unknown> }[]; total_deleted: number; row_limit: number; truncated: boolean; scan_limit_reached: boolean; output_limit_reached: boolean; partition: Record<string, string | null> }

export interface DeltaTotals { files: number; bytes: number; records: number | null; deletion_vector_files: number; deleted_rows: number }
export interface DeltaCompare {
  from_version: string; to_version: string; direction: 'forward' | 'backward'
  totals: { from: DeltaTotals; to: DeltaTotals; delta: Record<keyof DeltaTotals, number | null> }
  added_files: DeltaFile[]; removed_files: DeltaFile[]; added_total: number; removed_total: number; truncated: boolean
  deletion_vector_changes: { path: string; deleted_rows_before: number; deleted_rows_after: number; num_records: number | null }[]; deletion_vector_changes_total: number
  schema_changes: DeltaFieldChange[]; partition_columns: { from: string[]; to: string[]; changed: boolean }
  configuration_changes: Record<string, { old: string | null; new: string | null }>; protocol_changed: boolean; protocol: { from: Record<string, unknown>; to: Record<string, unknown> }
  operations_between: Record<string, number>; versions_between: number
}

export interface DeltaAnalytics {
  version: string
  files: { count: number; bytes: number; min: number | null; max: number | null; mean: number | null; median: number | null; p10: number | null; p90: number | null; target_file_bytes: number
    histogram: { label: string; min_bytes: number; max_bytes: number | null; files: number; bytes: number }[] }
  partitions: { count: number; top_by_files: { partition: string; files: number; bytes: number; records: number }[]; max_files: number; median_files: number; skew_ratio: number | null }
  deletion_vectors: { files: number; deleted_rows: number; high_ratio_files: number }
  growth: { version: number; timestamp_ms: number; files: number | null; bytes: number | null; records: number | null }[]
  commits: { per_day: { day: string; commits: number }[]; operations: { operation: string; commits: number }[] }
}

export interface DeltaStorageComparison {
  listed: boolean; listing_error?: string; truncated?: boolean; objects_listed?: number; live_files?: number; live_files_found?: number
  missing_files?: { path: string; size_bytes: number | null }[]; missing_total?: number
  missing_deletion_vectors?: { path: string; location: string | null }[]; missing_dv_total?: number
  unreferenced?: { path: string; size_bytes: number; mtime_ms: number | null }[]; unreferenced_total?: number; unreferenced_bytes?: number
  recent_unreferenced_skipped?: number; grace_hours?: number
  removed_still_present?: { path: string; size_bytes: number; deletion_timestamp_ms: number | null }[]; removed_still_present_total?: number; removed_still_present_bytes?: number
}

export interface DeltaPredicate { column: string; op: string; value?: unknown }
export interface DeltaScanPlan {
  version: string; total_candidate_files: number; total_bytes: number; total_records: number
  skipped_by_partition: { files: number; bytes: number }; skipped_by_statistics: { files: number; bytes: number }; remaining: { files: number; bytes: number; records: number }
  files_without_statistics: number; remaining_files_with_deletion_vectors: number; remaining_deleted_rows: number
  estimated_bytes_scanned: number; estimated_bytes_saved: number; pruning_ratio: number; skipped_samples: { path: string; stage: string; reason: string | null }[]; disclaimer: string
}
export interface DeltaCompactionPlan {
  version: string; target_bytes: number; min_file_bytes: number; min_input_files: number; files_before: number; files_after: number; files_rewritten: number; files_written: number
  bytes_rewritten: number; estimated_bytes_written: number; table_bytes: number; rewrite_fraction: number; partitions_affected: number; partitions_total: number
  single_file_bins_skipped: number; rewritten_files_with_deletion_vectors: number; already_compact: boolean; deletion_vector_rewrite_ratio: number
  partitions: { partition: string; files_before: number; files_rewritten: number; files_written: number; bytes_rewritten: number; files_after: number }[]; notes: string[]; disclaimer: string
}
export interface DeltaVacuumPlan {
  mode: 'listing' | 'log_only'; retention_hours: number; configured_retention_hours: number | null; cutoff_ms: number; now_ms: number
  deletable_files: number; deletable_bytes: number; by_reason: Record<string, number>
  samples: { path: string; size_bytes: number | null; mtime_ms: number | null; reason: string; log_path: string | null }[]
  removed_files_in_log: number; removed_files_past_retention: number; removed_files_within_retention: number; removed_bytes_within_retention: number; next_files_become_deletable_ms: number | null
  time_travel_impact: { versions_that_become_unreadable: number; affected_versions: number[]; oldest_affected: number | null; newest_affected: number | null; earliest_fully_readable_version: number; current_version_readable: boolean }
  warnings: string[]; disclaimer: string
}
export interface DeltaDeleteImpact {
  version: string; predicates: number; mode: 'deletion_vectors' | 'copy_on_write'; deletion_vectors_enabled: boolean; total_files: number; files_untouched: number
  files_dropped: { files: number; bytes: number; rows: number }; files_possibly_affected: { files: number; bytes: number; rows: number }
  rows_deleted_lower_bound: number; rows_deleted_upper_bound: number; bytes_to_rewrite: number; files_with_existing_deletion_vectors: number; files_with_unknown_row_counts: number
  dropped_samples: { path: string; size_bytes: number | null; records: number | null; partition: Record<string, string | null>; has_deletion_vector: boolean }[]
  possibly_affected_samples: { path: string; size_bytes: number | null; records: number | null; partition: Record<string, string | null>; has_deletion_vector: boolean }[]
  explanation: string; disclaimer: string
}
export interface DeltaLogFile {
  name: string; path: string; kind: string; label: string; version: number | null; end_version: number | null; part: number | null; parts: number | null; format: string
  size_bytes: number | null; mtime_ms: number | null; state: string; note: string; actions: number | null; commit_time_ms: number | null
}
export interface DeltaLogListing {
  items: DeltaLogFile[]; truncated: boolean; log_location: string
  summary: {
    files: number; bytes: number; commits: number; checkpoint_versions: number[]; latest_checkpoint: number | null; first_commit_file: number | null; latest_commit_file: number | null
    missing_commit_files: number[]; crc_files: number; compacted_files: number; has_last_checkpoint: boolean; loaded_from_checkpoint: number | null; history_complete: boolean
  }
}
export interface DeltaLogFileContent {
  name: string; path: string; kind: string; label: string; version: number | null; size_bytes: number | null; mtime_ms: number | null
  content_type: 'actions' | 'checkpoint' | 'json' | 'unsupported'
  action_counts?: Record<string, number>; total?: number; truncated?: boolean; actions?: Record<string, unknown>[]
  rows_total?: number; row_groups?: number; columns?: { name: string; type: string }[]; rows?: Record<string, unknown>[]; is_baseline?: boolean
  content?: unknown; note?: string
}
export interface DeltaSql { engine: string; version: string; table: string; disclaimer: string; templates: { id: string; title: string; sql: string; notes: string | null; destructive: boolean }[] }

export const deltaApi = {
  summary: (ref: string) => get<DeltaSummary>(`${d(ref)}/summary`),
  versions: (ref: string, offset = 0, limit = 50, operation?: string) => get<DeltaPage<DeltaVersion>>(`${d(ref)}/versions`, { offset, limit, operation }),
  version: (ref: string, version: string | number) => get<DeltaVersionDetail>(`${d(ref)}/versions/${encodeURIComponent(String(version))}`),
  schema: (ref: string) => get<DeltaSchemaView>(`${d(ref)}/schema`),
  log: (ref: string) => get<DeltaLogListing>(`${d(ref)}/log`),
  logFile: (ref: string, name: string, limit = 200) => get<DeltaLogFileContent>(`${d(ref)}/log/file`, { name, limit }),
  files: (ref: string, q: DeltaFilesQuery) => get<DeltaFilesPage>(`${d(ref)}/files`, { ...q }),
  groups: (ref: string, q: DeltaFilesQuery) => get<DeltaGroupsPage>(`${d(ref)}/files`, { ...q }),
  fileDetail: (ref: string, path: string) => get<DeltaFileDetail>(`${d(ref)}/files/detail`, { path }),
  fileRows: (ref: string, path: string, o: { version?: string; columns?: string[]; offset?: number; limit?: number; filters?: Record<string, unknown>; includeDeleted?: boolean }) =>
    get<DeltaFileRows>(`${d(ref)}/files/rows`, {
      path, version: o.version, columns: o.columns, offset: o.offset, limit: o.limit,
      filters: o.filters && Object.keys(o.filters).length ? JSON.stringify(o.filters) : undefined, include_deleted: o.includeDeleted || undefined,
    }),
  footer: (ref: string, path: string) => get<Record<string, unknown>>(`${d(ref)}/files/parquet`, { path }),
  deletionVectors: (ref: string, version?: string) => get<DeltaDvList>(`${d(ref)}/deletion-vectors`, { version }),
  inspectVector: (ref: string, path: string, version?: string) => get<DeltaDvInspect>(`${d(ref)}/deletion-vectors/inspect`, { path, version }),
  vectorBytes: (ref: string, path: string, version?: string) => get<DeltaDvBytes>(`${d(ref)}/deletion-vectors/bytes`, { path, version }),
  vectorRows: (ref: string, path: string, version?: string) => get<DeltaDvRows>(`${d(ref)}/deletion-vectors/rows`, { path, version }),
  compare: (ref: string, from_version: string, to_version: string, limit = 200) => get<DeltaCompare>(`${d(ref)}/compare`, { from_version, to_version, limit }),
  analytics: (ref: string, version?: string) => get<DeltaAnalytics>(`${d(ref)}/analytics`, { version }),
  storage: (ref: string) => get<DeltaStorageComparison>(`${d(ref)}/storage`),
  sql: (ref: string, engine: string, version?: string, datalake?: string) => get<DeltaSql>(`${d(ref)}/sql`, { engine, version, datalake }),
  scan: (ref: string, predicates: DeltaPredicate[], version?: string) => post<DeltaScanPlan>(`${d(ref)}/planners/scan`, { predicates, version: version ?? null }),
  compaction: (ref: string, body: { version?: string; target_bytes?: number; min_file_bytes?: number; min_input_files?: number; dv_rewrite_ratio?: number }) =>
    post<DeltaCompactionPlan>(`${d(ref)}/planners/compaction`, { ...body, version: body.version ?? null }),
  vacuum: (ref: string, body: { retention_hours?: number; use_listing?: boolean }) => post<DeltaVacuumPlan>(`${d(ref)}/planners/vacuum`, body),
  deleteImpact: (ref: string, predicates: DeltaPredicate[], version?: string) => post<DeltaDeleteImpact>(`${d(ref)}/planners/delete-impact`, { predicates, version: version ?? null }),
}
