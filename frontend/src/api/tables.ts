import { apiUrl, del, get, post, type Query } from './client'
import type {
  DeleteInspect, FileGroupsPage, FileHistory, FileLineage, FileQuery, FilesPage, Freshness, ManifestEntries, Manifest, MetadataVersion, Page,
  ParquetInfo, ParquetRows, PartitionGroups, PuffinInfo, RawNode, SavedFilter, Schema, SchemaCompareRow, FieldChange, SpecHistory, SortOrder, Ref,
  Snapshot, SnapshotDetail, SnapshotGraph, StatisticsFile, StorageChildren, StorageNotReady, StorageSummary, StorageTreemap, TableOverview,
  TreeResponse, Json,
} from './types'

const t = (ref: string) => `/tables/${encodeURIComponent(ref)}`

export type StorageMode = 'metadata' | 'storage' | 'compare'
export type StorageBuild = 'sync' | 'metadata'

export const tablesApi = {
  overview: (ref: string) => get<TableOverview>(t(ref)),
  freshness: (ref: string) => get<Freshness>(`${t(ref)}/freshness`),
  refresh: (ref: string) => post<Record<string, unknown>>(`${t(ref)}/refresh`),
  tree: (ref: string, node?: string, offset = 0, limit = 200) => get<TreeResponse>(`${t(ref)}/tree`, { node, offset, limit }),
  raw: (ref: string, node: string, limit = 200) => get<RawNode>(`${t(ref)}/raw`, { node, limit }),
  metadataVersions: (ref: string) => get<{ items: MetadataVersion[] }>(`${t(ref)}/metadata-versions`),
  snapshots: (ref: string, offset = 0, limit = 50, operation?: string) => get<Page<Snapshot>>(`${t(ref)}/snapshots`, { offset, limit, operation }),
  snapshotGraph: (ref: string) => get<SnapshotGraph>(`${t(ref)}/snapshots/graph`),
  snapshot: (ref: string, id: string) => get<SnapshotDetail>(`${t(ref)}/snapshots/${encodeURIComponent(id)}`),
  manifests: (ref: string, snapshotId: string, offset = 0, limit = 100, content?: string) =>
    get<Page<Manifest>>(`${t(ref)}/snapshots/${encodeURIComponent(snapshotId)}/manifests`, { offset, limit, content }),
  manifestEntries: (ref: string, snapshotId: string, index: number, offset = 0, limit = 50) =>
    get<ManifestEntries>(`${t(ref)}/snapshots/${encodeURIComponent(snapshotId)}/manifests/${index}/entries`, { offset, limit }),
  schemas: (ref: string) => get<{ current_schema_id: number; items: Schema[] }>(`${t(ref)}/schemas`),
  schemaHistory: (ref: string) => get<{ items: FieldChange[] }>(`${t(ref)}/schemas/history`),
  schemaCompare: (ref: string, left: number, right: number) => get<{ left: number; right: number; rows: SchemaCompareRow[] }>(`${t(ref)}/schemas/compare`, { left, right }),
  partitionSpecs: (ref: string) => get<{ items: SpecHistory[] }>(`${t(ref)}/partition-specs`),
  sortOrders: (ref: string) => get<{ default_sort_order_id: number; items: SortOrder[] }>(`${t(ref)}/sort-orders`),
  refs: (ref: string) => get<{ items: Ref[] }>(`${t(ref)}/refs`),
  statistics: (ref: string) => get<{ statistics: StatisticsFile[]; partition_statistics: Record<string, Json>[] }>(`${t(ref)}/statistics`),
}

export function fileQueryToParams(q: FileQuery): Query {
  return { ...q } as Query
}

export const filesApi = {
  list: (ref: string, q: FileQuery) => get<FilesPage>(`${t(ref)}/files`, fileQueryToParams(q)),
  groups: (ref: string, q: FileQuery) => get<FileGroupsPage>(`${t(ref)}/files`, fileQueryToParams(q)),
  history: (ref: string, path: string) => get<FileHistory>(`${t(ref)}/files/history`, { path }),
  lineage: (ref: string, path: string) => get<FileLineage>(`${t(ref)}/files/lineage`, { path }),
  entry: (ref: string, path: string) => get<RawNode>(`${t(ref)}/files/entry`, { path }),
  parquet: (ref: string, path: string, maxRowGroups = 200) => get<ParquetInfo>(`${t(ref)}/files/parquet`, { path, max_row_groups: maxRowGroups }),
  parquetRows: (ref: string, path: string, o: { columns?: string[]; offset?: number; limit?: number; filters?: Record<string, unknown>; count?: boolean }) =>
    get<ParquetRows>(`${t(ref)}/files/parquet/rows`, {
      path, columns: o.columns, offset: o.offset, limit: o.limit, count: o.count,
      filters: o.filters && Object.keys(o.filters).length ? JSON.stringify(o.filters) : undefined,
    }),
  puffin: (ref: string, path: string) => get<PuffinInfo>(`${t(ref)}/files/puffin`, { path }),
  deleteFile: (ref: string, path: string) => get<DeleteInspect>(`${t(ref)}/files/delete`, { path }),
  downloadUrl: (ref: string, path: string) => apiUrl(`${t(ref)}/files/download`, { path }),
  csvUrl: (ref: string, snapshotId?: string) => apiUrl(`${t(ref)}/export/files.csv`, { snapshot_id: snapshotId }),
  savedFilters: (scope: string) => get<{ items: SavedFilter[] }>('/saved-filters', { scope }),
  saveFilter: (scope: string, name: string, payload: Record<string, unknown>) => post<{ id: number }>('/saved-filters', { scope, name, payload }),
  deleteSavedFilter: (id: number) => del(`/saved-filters/${id}`),
  buildIndex: (ref: string) => post<{ job_id: string }>(`${t(ref)}/index`),
}

export const storageApi = {
  scan: (ref: string, max_objects?: number) => post<{ job_id: string }>(`${t(ref)}/storage/scan`, undefined, { max_objects }),
  summary: (ref: string, build?: StorageBuild) => get<StorageSummary | StorageNotReady>(`${t(ref)}/storage/summary`, { build }),
  children: (ref: string, o: { mode: StorageMode; directory?: string; role?: string; kind?: string; q?: string; offset?: number; limit?: number; build?: StorageBuild }) =>
    get<StorageChildren | { ready: false; nodes: []; total: 0 }>(`${t(ref)}/storage/children`, o as Query),
  treemap: (ref: string, o: { depth?: number; mode?: StorageMode; role?: string; build?: StorageBuild }) =>
    get<StorageTreemap | { ready: false }>(`${t(ref)}/storage/treemap`, o as Query),
  partitions: (ref: string, snapshotId?: string, offset = 0, limit = 100) => get<PartitionGroups>(`${t(ref)}/storage/partitions`, { snapshot_id: snapshotId, offset, limit }),
  path: (ref: string, path: string) =>
    get<{ path: string; classification: { role: string; kind: string } | null; manifest_entries: number; physical: { exists: boolean | null; size?: number | null; mtime_ms?: number | null; error?: string }; type_guess: string }>(`${t(ref)}/storage/path`, { path }),
}
