/* Hand-derived from docs/openapi.json and the backend route modules. */

export type Page<T> = { items: T[]; total: number; offset: number; limit: number }
export type Json = string | number | boolean | null | Json[] | { [k: string]: Json }

// ---------------------------------------------------------------- auth
export interface AuthConfig { local: boolean; ldap: boolean; oidc: boolean; demo_mode: boolean }
export interface User {
  id: number
  username: string
  display_name: string | null
  email: string | null
  role: 'viewer' | 'analyst' | 'connection_manager' | 'admin' | string
  permissions: string[]
  auth_source: string
}
export interface LoginResult { access_token: string; token_type: string; expires_at: string; user: User }
export interface AdminUser {
  id: number; username: string; display_name: string | null; email: string | null; role: string
  is_active: boolean; auth_source: string; last_login_at: string | null
}
export interface AdminUsers { items: AdminUser[]; roles: string[]; permissions: Record<string, string[]> }

// ---------------------------------------------------------------- capabilities
export interface Capabilities {
  formats: { format: string; name: string; status: 'supported' | 'contract-only' | string }[]
  catalogs: { type: string; name: string }[]
  storage: { type: string; name: string }[]
  readers: { name: string; extensions: string[] }[]
  diagnostics: { id: string; title: string; category: string; dimension: string; formats: string[] }[]
  demo_mode: boolean
  jobs_mode: string
  limits: { max_row_preview: number; max_download_bytes: number }
}

// ---------------------------------------------------------------- connections
export type CatalogType = 'rest' | 'glue' | 'filesystem' | 'path'
export type StorageType = 's3' | 'minio' | 'local'
export interface Connection {
  id: number
  name: string
  description: string | null
  is_demo: boolean
  shared: boolean
  owner: string | null
  catalog_type: CatalogType
  catalog_config: Record<string, unknown>
  storage_type: StorageType
  storage_config: Record<string, unknown>
  allowed_prefixes: string[]
  created_at: string | null
  updated_at: string | null
}
export interface ConnectionInput {
  name: string
  description?: string | null
  shared: boolean
  catalog_type: CatalogType
  catalog_config: Record<string, unknown>
  storage_type: StorageType
  storage_config: Record<string, unknown>
  allowed_prefixes: string[]
}
export interface TestStage { stage: string; status: 'ok' | 'failed' | 'skipped' | string; message?: string | null; hint?: string | null; details?: Record<string, unknown> | null }
export interface ConnectionTestResult { ok: boolean; stages: TestStage[]; [k: string]: unknown }
export interface NamespaceItem { namespace: string[]; name: string }
export interface CatalogTable { ident: string; name: string; namespace: string[]; table_ref: string; metadata_location: string | null; format?: string | null }
export interface SearchHit {
  connection_id: number; connection: string; ident: string; table_ref: string
  format?: string; format_version?: number; last_updated_ms?: number | null; location?: string
}
export interface SearchResult { items: SearchHit[]; total: number; metadata_tables_loaded: number; candidates_truncated: boolean; errors: { connection?: string; table?: string; error: string }[] }
export interface SearchParams {
  q?: string; format?: string; format_version?: number; column?: string; partition_field?: string
  property?: string; updated_after_ms?: number; connection_id?: number; max_candidates?: number
}
export interface FavoriteItem { table_ref: string; label: string | null }
export interface RecentItem { table_ref: string; label: string | null; opened_at: string }

// ---------------------------------------------------------------- schema / table
export interface SchemaField {
  id: number; name: string; type: string; required: boolean; doc: string | null
  children: SchemaField[]; initial_default: unknown; write_default: unknown
}
export interface Schema { schema_id: number; fields: SchemaField[]; identifier_field_ids: number[] }
export interface PartitionField { field_id: number | null; source_id: number; name: string; transform: string }
export interface PartitionSpec { spec_id: number; fields: PartitionField[] }
export interface SortField { source_id: number; transform: string; direction: string; null_order: string }
export interface SortOrder { order_id: number; fields: SortField[] }
export interface Ref { name: string; kind: 'branch' | 'tag' | string; version_id: string; max_ref_age_ms: number | null; max_snapshot_age_ms: number | null; min_snapshots_to_keep: number | null }
export interface TableCapabilities {
  format: string; format_version: number
  uses_position_deletes: boolean; uses_equality_deletes: boolean; uses_deletion_vectors: boolean; uses_row_lineage: boolean
  uses_nested_types: boolean; uses_variant_type: boolean; uses_geo_types: boolean; uses_default_values: boolean
  uses_unknown_type: boolean; uses_timestamp_nanos: boolean
  partition_transforms: string[]; has_partition_evolution: boolean; has_schema_evolution: boolean
  has_branches_or_tags: boolean; has_statistics_files: boolean; has_encryption: boolean
  supports: string[]
}
export interface TableInfo {
  ident: string; name: string; namespace: string[]; format: string; format_version: number; table_uuid: string | null
  location: string; metadata_location: string | null; current_version_id: string | null
  current_schema_id: number | null; current_spec_id: number | null; default_sort_order_id: number | null
  last_updated_ms: number | null; properties: Record<string, string>
  schemas: Schema[]; partition_specs: PartitionSpec[]; sort_orders: SortOrder[]; refs: Ref[]
  version_count: number; capabilities: TableCapabilities; catalog: string | null; connection_id: number | null; loaded_at_ms: number
}
export interface TableOverview {
  table_ref: string
  table: TableInfo
  counters: {
    snapshots: number; schemas: number; partition_specs: number; sort_orders: number; refs: number
    manifests: number; data_manifests: number; delete_manifests: number
    data_files: number | null; delete_files: number; total_bytes: number | null; total_records: number | null; source: string
  }
  current_snapshot: { id: string; timestamp_ms: number; operation: string | null; manifest_list: string } | null
  index_ready: boolean
}
export interface Freshness {
  loaded_metadata_location: string | null; latest_metadata_location: string | null; stale: boolean
  loaded_metadata_version: number | null; latest_metadata_version: number | null
  table_loaded_at_ms: number; last_checked_at_ms: number; last_successful_refresh_at_ms: number
  cache_age_seconds: number; cache_ttl_seconds: number; current_metadata_file: string | null; message: string
}
export interface OpenTableResult { table_ref: string; table: TableInfo }

// ---------------------------------------------------------------- tree / raw
export interface MetadataNode {
  id: string; label: string; kind: string; path: string | null; has_children: boolean
  count: number | null; badges: string[]; attrs: Record<string, unknown>
}
export interface TreeResponse { node: string; offset: number; limit: number; nodes: MetadataNode[]; has_more: boolean }
export interface RawNode { source: string; kind: string; content: Json }
export interface MetadataVersion { metadata_file: string; timestamp_ms: number | null; current: boolean }

// ---------------------------------------------------------------- snapshots
export interface Snapshot {
  version_id: string; parent_id: string | null; timestamp_ms: number; operation: string | null
  summary: Record<string, string>; schema_id: number | null; manifest_list: string | null; sequence_number: number | null
  added_files: number | null; removed_files: number | null; added_records: number | null; deleted_records: number | null
  total_records: number | null; total_bytes: number | null; total_data_files: number | null; total_delete_files: number | null
  first_row_id: number | null; refs: string[]; is_current: boolean
}
export interface SnapshotDetail extends Snapshot {
  raw: Record<string, Json>; manifest_count: number; data_manifests: number; delete_manifests: number; schema: Schema | null
}
export interface SnapshotGraph {
  nodes: { id: string; timestamp_ms: number; operation: string | null; sequence_number: number | null; is_current: boolean; refs: string[] }[]
  edges: { from: string; to: string }[]
  dangling_parents: { snapshot: string; missing_parent: string }[]
  refs: Ref[]
  snapshot_log: { 'timestamp-ms': number; 'snapshot-id': number }[]
}
export interface PartitionSummary { contains_null?: boolean; contains_nan?: boolean | null; lower_bound?: unknown; upper_bound?: unknown; [k: string]: unknown }
export interface Manifest {
  index: number; path: string; length: number | null; partition_spec_id: number | null; content: 'data' | 'deletes' | string
  sequence_number: number | null; min_sequence_number: number | null; added_snapshot_id: string | null
  added_files_count: number | null; existing_files_count: number | null; deleted_files_count: number | null
  added_rows_count: number | null; existing_rows_count: number | null; deleted_rows_count: number | null
  partitions: PartitionSummary[]; has_key_metadata: boolean; first_row_id: number | null
}
export interface ColumnStats {
  field_id: number; column: string | null; value_count: number | null; null_count: number | null; nan_count: number | null
  size_bytes: number | null; lower_bound: unknown; upper_bound: unknown
}
export interface FileRef {
  path: string
  file_type: 'data' | 'position_delete' | 'equality_delete' | 'deletion_vector' | string
  role: string
  size_bytes: number | null; record_count: number | null; file_format: string | null; content_type: string | null
  status: 'existing' | 'added' | 'deleted' | null
  partition: Record<string, unknown>; partition_spec_id: number | null; snapshot_id: string | null
  sequence_number: number | null; file_sequence_number: number | null; manifest_path: string | null
  statistics: { record_count: number; size_bytes: number; columns: ColumnStats[]; split_offsets: number[]; sort_order_id: number | null } | null
  referenced_data_file: string | null; equality_ids: number[]
  content_offset: number | null; content_size_in_bytes: number | null; first_row_id: number | null; extra: Record<string, unknown>
}
export interface ManifestEntry extends FileRef { entry_status?: string; data_sequence_number?: number | null }
export interface ManifestEntries extends Page<ManifestEntry> {
  manifest: Omit<Manifest, 'index'>
  header: { partition_spec_id: number | null; format_version: number | null; content: string | null }
}

// ---------------------------------------------------------------- files
export interface FilesPage extends Page<FileRef> { snapshot_id: string | null }
export interface FileGroup { grp: string | null; files: number; records: number; bytes: number; avg_size: number; min_size: number; max_size: number }
export interface FileGroupsPage extends Page<FileGroup> { snapshot_id: string | null; grouped_by: string }
export interface FileHistory {
  path: string
  entries: { entry_status: string; added_in_snapshot: string | null; manifest: string; sequence_number: number | null; referenced_by_snapshots: string[] }[]
  first_snapshot: string | null
  live_in_snapshots: string[]
}
export interface FileLineage {
  path: string
  chain: { file: string; entry_status: string; manifest: string; manifest_list: string | null; snapshot_id: string; timestamp_ms: number | null; operation: string | null; metadata_file: string }[]
}
export interface SavedFilter { id: number; scope: string; name: string; payload: Record<string, unknown> }
export interface FileQuery {
  snapshot_id?: string; manifest?: string; content_type?: string[]; status?: string[]; path?: string; partition?: string
  file_format?: string; added_in_snapshot?: string; min_size?: number; max_size?: number; bounds_column?: string; bounds_value?: string
  group_by?: string; sort?: string; desc?: boolean; with_stats?: boolean; offset?: number; limit?: number
}

// ---------------------------------------------------------------- schemas
export interface FieldChange {
  field_id: number; change: string; old_name: string | null; new_name: string | null; old_type: string | null; new_type: string | null
  version_id: string | null; timestamp_ms: number | null; schema_id: number | null
}
export interface SchemaCompareRow { field_id: number; state: string; left: { name: string; type: string; required: boolean } | null; right: { name: string; type: string; required: boolean } | null }
export interface SpecHistory extends PartitionSpec { default: boolean; first_used_in_snapshot: string | null; first_used_ms: number | null; files_written: number }
export interface StatisticsFile {
  'snapshot-id': number; 'statistics-path': string; 'file-size-in-bytes': number; 'file-footer-size-in-bytes': number
  'blob-metadata': { type: string; 'snapshot-id': number; 'sequence-number': number; fields: number[]; properties?: Record<string, string> }[]
}

// ---------------------------------------------------------------- storage
export type StorageRole = 'live' | 'historical' | 'orphan' | 'missing' | 'outside_location' | 'delete_file' | 'metadata_file' | 'statistics_file' | 'unknown'
export interface StorageNotReady { ready: false; hint?: string }
export interface StorageSummary {
  ready: true
  by_role: Record<string, { files: number; bytes: number; kinds: Record<string, number> }>
  listed: boolean
  outside_location_examples: unknown[]
}
export interface StorageFolder {
  type: 'folder'; name: string; path: string; file_count: number; total_bytes: number; total_rows: number | null; avg_file_bytes: number | null
  live: number; historical: number; orphan: number; missing: number; delete_files: number; outside: number
}
export interface StorageFile {
  type: 'file'; name: string; path: string; kind: string; role: string; size: number | null; records: number | null
  in_metadata: boolean; in_storage: boolean | null; partition: string | null; snapshot_count: number | null; recent: boolean
}
export type StorageNode = StorageFolder | StorageFile
export interface StorageChildren { ready: true; directory: string; mode: string; total: number; offset: number; limit: number; nodes: StorageNode[] }
export interface TreemapNode { name: string; path: string; files: number; bytes: number; children: TreemapNode[]; orphan?: number; missing?: number }
export interface StorageTreemap { ready: true; root: TreemapNode }
export interface PartitionGroups { snapshot_id: number | null; total: number; groups: FileGroup[] }

// ---------------------------------------------------------------- readers
export interface ParquetColumnChunk {
  column: string; physical_type: string; compression: string; encodings: string[]; num_values: number
  total_compressed_size: number; total_uncompressed_size: number; data_page_offset: number | null; dictionary_page_offset: number | null
  has_dictionary_page: boolean; has_column_index: boolean; has_offset_index: boolean
  statistics: { min: unknown; max: unknown; null_count: number | null; distinct_count: number | null } | null
}
export interface ParquetInfo {
  path: string; created_by: string | null; format_version: string; num_rows: number; num_row_groups: number; num_columns: number
  serialized_footer_size: number; key_value_metadata: Record<string, string>
  schema: { name: string; physical_type: string; logical_type: string; converted_type: string; max_definition_level: number; max_repetition_level: number; field_id: number | null }[]
  row_groups: { index: number; num_rows: number; total_byte_size: number; compressed_size: number; columns: ParquetColumnChunk[] }[]
  row_groups_truncated: boolean; page_index_present: boolean
}
export interface ParquetRows {
  path: string; columns: string[]; offset: number; limit: number; rows: Record<string, unknown>[]; returned: number
  row_groups_skipped_by_statistics: number; rows_scanned: number; scan_truncated: boolean
  matching_rows?: number | null; matching_rows_lower_bound?: number | null; total_rows?: number | null
}
export interface PuffinInfo {
  path: string; size: number; header_magic: string; footer_payload_size: number; flags: unknown; properties: Record<string, string>; blob_count: number
  blobs: { type: string; fields: number[]; snapshot_id: number | null; sequence_number: number | null; offset: number; length: number; compression_codec: string | null; properties: Record<string, string> }[]
}
export type DeleteInspect =
  | { kind: 'position_deletes'; path: string; total_rows: number; rows_scanned: number; scan_truncated: boolean; referenced_data_files: number; deletes_per_data_file: { file_path: string; deleted_rows: number }[]; sample: { file_path: string; pos: number }[] }
  | { kind: 'equality_deletes'; path: string; total_rows: number; equality_ids: number[]; columns: { name: string; type: string; field_id: number | null }[]; sample: Record<string, unknown>[] }
  | {
      kind: 'deletion_vector'; puffin_path: string; offset: number; length: number; encoding: string; referenced_data_file: string | null; cardinality: number
      max_position: number | null; ranges: [number, number][]; ranges_truncated: boolean; data_file_records: number | null; deleted_fraction: number | null
      problems: string[]; crc32_valid?: boolean | null; crc32_expected?: number | null; crc32_actual?: number | null; declared_length?: number | null
    }

// ---------------------------------------------------------------- diagnostics
export type Severity = 'critical' | 'high' | 'medium' | 'low' | 'info'
export type FindingStatus = 'fail' | 'pass' | 'not_applicable' | 'skipped'
export interface Finding {
  finding_id: string; title: string; severity: Severity; status: FindingStatus; category: string; description: string
  affected_node: string | null; evidence: string[]; measured: Record<string, unknown>
  why_it_matters: string | null; impact: string | null; recommendation: string | null
  affected_files: string[]; affected_snapshots: string[]; confidence: string; applicable_formats: string[]
}
export interface HealthDimension { score: number; checks_run: number; checks_failed: number; penalty: number }
export interface DiagnosticsReport {
  findings: Finding[]
  health: {
    overall: number
    dimensions: Record<string, HealthDimension>
    methodology: { summary: string; penalties: Record<string, number>; dimension_weights: Record<string, number>; [k: string]: unknown }
  }
  ran: string[]; duration_ms: number; snapshot_id: string | null; generated_at_ms: number
  storage_comparison?: Record<string, unknown>; metadata_location?: string
  run_id?: number; created_at?: string; stale?: boolean
  analysis_summary?: Record<string, unknown>
}
export interface DiagnosticsHistoryItem { run_id: number; created_at: string; overall: number; snapshot_id: string | null; dimensions: Record<string, number>; failed: number }

// ---------------------------------------------------------------- analytics
export interface SizeBucket { bucket: string; min: number; max: number; files: number; bytes: number }
export interface FileAnalytics {
  snapshot_id: string | null; filters: Record<string, unknown>; size_histogram: SizeBucket[]
  size_categories: { small: number; target: number; oversized: number; total: number; small_threshold_bytes: number; oversized_threshold_bytes: number; target_file_bytes: number }
  partition_heatmap: { partition: string; values: Record<string, unknown>; files: number; bytes: number; records: number }[]
  files_per_partition: { partition: string; files: number }[]
  bytes_per_partition: { partition: string; bytes: number }[]
}
export interface GrowthPoint {
  snapshot_id: string; timestamp_ms: number; operation: string | null; total_records: number | null; total_bytes: number | null
  total_data_files: number | null; total_delete_files: number | null; added_records: number | null; added_files: number | null; deleted_records: number | null
}
export interface Growth { source: string; series: GrowthPoint[] }
export interface CommitActivity {
  unit: string; timeline: { bucket: string; commits: number }[]; operations: { operation: string; commits: number }[]
  writers: { writer: string; commits: number }[]; writer_fields_seen: Record<string, Record<string, number>>
  snapshot_timeline: { snapshot_id: string; timestamp_ms: number; operation: string | null; added_records: number | null; added_files: number | null }[]
  total_commits: number
}

// ---------------------------------------------------------------- planners
export interface Predicate { column: string; op: 'eq' | 'ne' | 'lt' | 'le' | 'gt' | 'ge' | 'in' | 'is_null' | 'not_null'; value?: unknown }
export interface ScanPlan {
  snapshot_id: string | null; predicates: { column: string; type: string; op: string; value: unknown; raw: unknown }[]
  total_candidate_files: number; total_bytes: number; total_records: number
  skipped_by_partition: { files: number; bytes: number }; skipped_by_column_bounds: { files: number; bytes: number }
  remaining: { files: number; bytes: number; records: number }; estimated_bytes_scanned: number; estimated_bytes_saved: number; pruning_ratio: number
  applicable_delete_files: { total: number; by_type: Record<string, number>; bytes: number }
  skipped_samples: { path: string; stage: string; reason: string }[]; notes: Record<string, unknown>; estimate: boolean; disclaimer: string
}
export interface RetentionRules {
  min_snapshots_to_keep?: number; max_snapshot_age_ms?: number; max_age_days?: number; keep_last_n?: number; keep_days?: number
  default_max_ref_age_ms?: number; refs?: Record<string, Record<string, number>>
}
export interface RetentionPlan {
  rules_applied: Record<string, unknown>; total_snapshots: number
  retained: { snapshot_id: string; reasons: string[] }[]
  expire: { snapshot_id: string; timestamp_ms: number; operation: string | null; reasons?: string[] }[]
  expired_refs: { ref: string; type: string; snapshot_id: string; age_ms: number; max_ref_age_ms: number }[]
  files_affected: { data_and_delete_files: number; by_type: Record<string, number>; manifests: number; manifest_lists: number }
  files_still_referenced_by_retained_snapshots: number; estimated_bytes_freed: number; estimate: boolean; notes: string[]
}
export interface RuleSet { id: number; name: string; rules: RetentionRules; table_ref: string | null }
export interface RetentionCompare { a: { name: string; plan: RetentionPlan }; b: { name: string; plan: RetentionPlan }; comparison: Record<string, unknown> }
export interface CompactionPlan {
  snapshot_id: string | null; target_file_bytes: number; eligible_range_bytes: [number, number]; min_input_files: number
  partitions: number; partitions_to_compact: number; total_data_files: number; eligible_files: number; estimated_output_files: number; file_count_after: number
  estimated_input_bytes: number; estimated_storage_impact: { temporary_additional_bytes: number; steady_state_delta_bytes: number; note: string }
  rows: { partition: string; files: number; bytes: number; eligible_files: number; eligible_bytes: number; will_compact: boolean; estimated_output_files: number; files_reduced: number; data_files_with_enough_deletes: number; delete_files_dropped: number }[]
  rows_truncated: boolean; estimate: boolean; notes: string[]
}
export interface DeleteImpact {
  snapshot_id: string | null; total_data_files: number; total_data_files_with_deletes: number
  ranked_files: { path: string; partition: string; records: number; size: number; position_deletes: number; deletion_vector_deletes: number; equality_delete_files: number; equality_delete_rows_upper_bound: number; estimated_deleted_rows: number | null; known_deleted_rows: number; known_deleted_fraction: number }[]
  delete_files: { total: number; position: number; equality: number; deletion_vectors: number }
  position_delete_files_scanned: number; unattributed_position_delete_rows: number; notes: string[]
}
export interface LegacyEmptyDeleteImpact {
  snapshot_id: string | null
  total_data_files_with_deletes: 0
  ranked_files: []
  notes: string[]
}

// ---------------------------------------------------------------- diffs / compare
export interface SnapshotDiff {
  from_id: string; to_id: string; summary_changes: Record<string, { from: string | null; to: string | null }>
  schema_changes: FieldChange[]; spec_changed: boolean; sort_order_changed: boolean
  property_changes: Record<string, { from: string | null; to: string | null }>; ref_changes: Record<string, unknown>[]
  added_files: FileRef[]; removed_files: FileRef[]
  replaced_files: { partition: string; removed_files: number; added_files: number; removed_paths: string[]; added_paths: string[] }[]
  added_delete_files: FileRef[]; removed_delete_files: FileRef[]; record_delta: number; bytes_delta: number
  totals: Record<string, unknown>; truncated: boolean
}
export interface MetadataDiff {
  from: string; to: string; changes: { path: string; change: 'added' | 'removed' | 'changed' | string; old?: Json; new?: Json }[]
  change_count: number; truncated: boolean; schema_changes: FieldChange[]; property_changes: Record<string, unknown>
  snapshots_added: string[]; snapshots_removed: string[]; format_version: { from: number; to: number }; current_snapshot: { from: number | null; to: number | null }
}
export interface TableComparison {
  labels: string[]
  tables: Record<string, {
    ident: string; format_version: number; location: string; snapshots: number; properties: Record<string, string>
    partition_spec: string[]; sort_order: string[]; total_records: number | null; total_bytes: number | null; data_files: number | null; avg_file_bytes: number | null
    size_histogram: SizeBucket[]; files_per_partition: { partitions: number; max: number; avg: number }
    column_bounds: Record<string, { field_id: number; type: string; min: unknown; max: unknown; null_count: number | null; value_count: number | null }>
  }>
  schema: { column: string; types: Record<string, string | null>; identical: boolean }[]
  properties: { key: string; values: Record<string, string | null>; identical: boolean }[]
}

// ---------------------------------------------------------------- teradata / sql
export interface TeradataReleases {
  rules_version: string; source: string
  releases: { id: string; name: string; description: string; illustrative: boolean }[]
  features: { id: string; label: string; detect: string; category: string }[]
}
export type TdStatus = 'supported' | 'partial' | 'unsupported' | 'unknown' | string
export interface TdFeatureRow {
  feature: string; label: string; category: string; used_by_table: boolean; status: TdStatus; release: string; release_name: string
  since_release: string | null; source: string | null; confirmed_by: string | null; requires_confirmation: boolean
  explanation: string | null; spec_note: string | null; potential_impact: string | null
}
export interface TdCompatibility {
  rules_version: string; rules_source: string; features_used: { id: string; label: string; category: string }[]
  releases: { release: string; name: string; illustrative: boolean; verdict: string; worst_status: TdStatus; requires_confirmation: boolean; features: TdFeatureRow[]; counts: Record<string, number> }[]
  notice: string
}
export interface TdInsights {
  compatibility_summary: { release: string; verdict: string; counts: Record<string, number> }[]
  insights: { id: string; title: string; severity: string; evidence: string[]; measured: Record<string, unknown>; recommendation: string }[]
}
export interface SqlEngines {
  profiles_version: string; source: string
  engines: Record<string, { label: string; versions: { id: string; min_iceberg?: string; note?: string }[]; features: Record<string, { verified: boolean; source: string | null }> }>
}
export interface SqlSnippet { feature: string; label: string; available: boolean; verified: boolean; sql: string | null; text?: string; source: string | null; comment: string }
export interface SqlResult { engine: string; engine_label: string; table: string; snapshot_id: string | null; snippets: SqlSnippet[]; warnings: string[]; profiles_source: string }
export interface DdlResult { release: string; verified_template: boolean; template_source: string | null; warnings: string[]; statements: { name: string; sql: string }[]; script: string; templates_source: string }
export interface DdlInput { connection_id: number; release: string; datalake_name?: string; authorization_name?: string; catalog_authorization_name?: string }

// ---------------------------------------------------------------- jobs / reports / exports
export type JobStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
export interface Job {
  id: string; kind: string; status: JobStatus; progress: number; message: string | null; error: string | null
  result: Record<string, unknown> | null; created_at: string | null; started_at: string | null; finished_at: string | null; cancel_requested: boolean
}
export interface ReportInput { format: 'html' | 'pdf'; include_storage: boolean; include_diagnostics: boolean; compare_snapshots?: [string, string]; background: boolean }
export interface GoldenCompareResult { [k: string]: unknown }
export interface GoldenItem { name: string; table_ref: string; created_by: string; created_at: string }

// ---------------------------------------------------------------- investigations
export interface Investigation {
  id: number; name: string; owner: string | null; owner_id: number; shared: boolean; table_ref: string; snapshot_id: string | null
  selected_nodes: string[]; filters: Record<string, unknown>; comparisons: Record<string, unknown>[]
  diagnostics: Record<string, unknown> | null; notes: string; created_at: string; updated_at: string
}
export interface InvestigationInput {
  name: string; table_ref: string; snapshot_id?: string | null; selected_nodes: string[]; filters: Record<string, unknown>
  comparisons: Record<string, unknown>[]; diagnostics?: Record<string, unknown> | null; notes: string; shared: boolean
}

// ---------------------------------------------------------------- alerts / admin
export interface AlertChannel { id: number; name: string; kind: 'slack' | 'teams' | 'webhook'; url_ref: string | null; enabled: boolean }
export interface AlertRule { id: number; name: string; table_ref: string; kind: string; config: Record<string, unknown>; channel_ids: number[]; enabled: boolean; interval_minutes: number; last_run_at: string | null }
export interface AlertDelivery { id: number; rule_id: number | null; channel_id: number | null; ts: string; status: string; attempts: number; response_code: number | null; error: string | null; summary: unknown }
export interface AdminSettings {
  max_row_preview: number; max_download_bytes: number; query_timeout_seconds: number; cache_ttl_seconds: number; worker_concurrency: number
  max_page_size: number; default_page_size: number; audit_retention_days: number; manifest_read_concurrency: number
  thresholds: Record<string, number>; scoring: Record<string, unknown>; bounds: Record<string, [number, number]>
}
export interface AuditEntry { id: number; ts: string; user: string | null; action: string; target_type: string | null; target: string | null; ip: string | null; correlation_id: string | null; details: Record<string, unknown> }
export interface ConfigDocument { name: string; source: string; text: string }
export interface GuideItem { name: string; title: string }
