import type { FileQuery } from '@/api/types'

export interface FileFilters {
  manifest: string
  content_type: string[]
  status: string[]
  path: string
  partition: string
  file_format: string
  added_in_snapshot: string
  min_size: string
  max_size: string
  bounds_column: string
  bounds_value: string
  group_by: string
  sort: string
  desc: boolean
  offset: number
  limit: number
  snapshot_id: string
}

export const DEFAULT_FILE_FILTERS: FileFilters = {
  manifest: '', content_type: [], status: [], path: '', partition: '', file_format: '', added_in_snapshot: '', min_size: '', max_size: '',
  bounds_column: '', bounds_value: '', group_by: '', sort: 'path', desc: false, offset: 0, limit: 100, snapshot_id: '',
}

export const CONTENT_TYPES = ['data', 'position_delete', 'equality_delete', 'deletion_vector'] as const
export const ENTRY_STATUSES = ['existing', 'added', 'deleted'] as const
export const GROUP_BYS = ['partition', 'manifest', 'format', 'snapshot', 'content', 'status'] as const

const num = (v: string | null, d: number) => {
  const n = v === null || v === '' ? NaN : Number.parseInt(v, 10)
  return Number.isFinite(n) && n >= 0 ? n : d
}

export function filtersFromParams(sp: URLSearchParams): FileFilters {
  const f = DEFAULT_FILE_FILTERS
  return {
    manifest: sp.get('manifest') ?? f.manifest,
    content_type: sp.getAll('content_type'),
    status: sp.getAll('status'),
    path: sp.get('path') ?? f.path,
    partition: sp.get('partition') ?? f.partition,
    file_format: sp.get('file_format') ?? f.file_format,
    added_in_snapshot: sp.get('added_in_snapshot') ?? f.added_in_snapshot,
    min_size: sp.get('min_size') ?? f.min_size,
    max_size: sp.get('max_size') ?? f.max_size,
    bounds_column: sp.get('bounds_column') ?? f.bounds_column,
    bounds_value: sp.get('bounds_value') ?? f.bounds_value,
    group_by: sp.get('group_by') ?? f.group_by,
    sort: sp.get('sort') ?? f.sort,
    desc: sp.get('desc') === 'true',
    offset: num(sp.get('offset'), 0),
    limit: Math.min(1000, Math.max(1, num(sp.get('limit'), f.limit))),
    snapshot_id: sp.get('snapshot') ?? '',
  }
}

/** Only non-default values are written so URLs stay short and every view is a stable permalink. */
export function filtersToParams(f: FileFilters): URLSearchParams {
  const sp = new URLSearchParams()
  const set = (k: string, v: string) => { if (v !== '') sp.set(k, v) }
  set('manifest', f.manifest)
  f.content_type.forEach((v) => sp.append('content_type', v))
  f.status.forEach((v) => sp.append('status', v))
  set('path', f.path); set('partition', f.partition); set('file_format', f.file_format); set('added_in_snapshot', f.added_in_snapshot)
  set('min_size', f.min_size); set('max_size', f.max_size); set('bounds_column', f.bounds_column); set('bounds_value', f.bounds_value)
  set('group_by', f.group_by)
  if (f.sort !== 'path') sp.set('sort', f.sort)
  if (f.desc) sp.set('desc', 'true')
  if (f.offset > 0) sp.set('offset', String(f.offset))
  if (f.limit !== DEFAULT_FILE_FILTERS.limit) sp.set('limit', String(f.limit))
  set('snapshot', f.snapshot_id)
  return sp
}

const toInt = (s: string): number | undefined => {
  if (s.trim() === '') return undefined
  const n = Number(s)
  return Number.isFinite(n) && n >= 0 ? Math.floor(n) : undefined
}

/** Maps UI filters to the GET /files query. A column-bounds filter needs both column and value. */
export function filtersToQuery(f: FileFilters, snapshotId?: string | null): FileQuery {
  const q: FileQuery = {
    snapshot_id: snapshotId || f.snapshot_id || undefined,
    manifest: f.manifest || undefined,
    content_type: f.content_type.length ? f.content_type : undefined,
    status: f.status.length ? f.status : undefined,
    path: f.path || undefined,
    partition: f.partition || undefined,
    file_format: f.file_format || undefined,
    added_in_snapshot: f.added_in_snapshot || undefined,
    min_size: toInt(f.min_size),
    max_size: toInt(f.max_size),
    group_by: f.group_by || undefined,
    sort: f.sort,
    desc: f.desc || undefined,
    offset: f.offset,
    limit: f.limit,
  }
  if (f.bounds_column && f.bounds_value !== '') {
    q.bounds_column = f.bounds_column
    q.bounds_value = f.bounds_value
  }
  return q
}

export function activeFilterCount(f: FileFilters): number {
  return [f.manifest, f.path, f.partition, f.file_format, f.added_in_snapshot, f.min_size, f.max_size, f.bounds_column && f.bounds_value ? 'b' : ''].filter(Boolean).length + (f.content_type.length ? 1 : 0) + (f.status.length ? 1 : 0)
}

/** Filters worth saving/sharing (excludes paging). */
export function filtersToPayload(f: FileFilters): Record<string, unknown> {
  const { offset: _o, limit: _l, ...rest } = f
  return rest
}
export function payloadToFilters(p: Record<string, unknown>): FileFilters {
  return { ...DEFAULT_FILE_FILTERS, ...(p as Partial<FileFilters>), offset: 0 }
}
