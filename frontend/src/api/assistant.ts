import { get, post } from './client'
import type { MetadataNode } from './types'

const t = (ref: string) => `/tables/${encodeURIComponent(ref)}`

export interface FileTreePage {
  nodes: MetadataNode[]
  total: number
  offset: number
  limit: number
  has_more: boolean
  snapshot_id: string | null
}

export interface DiagramSnapshot {
  id: string; snapshot_id: string; ordinal: number; operation: string | null; timestamp_ms: number; is_current: boolean; refs: string[]
}
export interface DiagramMetadataFile {
  id: string; path: string; raw: string; name: string; version: number | null; current: boolean; missing: boolean; timestamp_ms: number | null
  snapshot_count: number; snapshots: DiagramSnapshot[]
}
export interface DiagramManifestList {
  id: string; snapshot_id: string; path: string | null; name: string; operation: string | null; timestamp_ms: number
  manifests: number; readable: boolean; error: string | null
}
export interface DiagramManifest {
  id: string; path: string; name: string; content: string; spec_id: number | null; size: number | null
  added_files: number | null; existing_files: number | null; deleted_files: number | null; live_files: number; live_rows: number
  sequence_number: number | null; used_by: string[]; formats: string[]; readable: boolean; raw: string | null
}
export interface DiagramStack {
  id: string; manifest_id: string; kind: 'data' | 'delete'; files: number; rows: number; deleted_entries: number | null; formats: string[]; readable: boolean
}
export interface DiagramEdge { from: string; to: string; kind: 'catalog' | 'snapshot-list' | 'list-manifest' | 'manifest-files' }
export interface LayoutGraph {
  catalog: { id: string; label: string; metadata_location: string }
  metadata_files: DiagramMetadataFile[]
  manifest_lists: DiagramManifestList[]
  manifests: DiagramManifest[]
  data_stacks: DiagramStack[]
  edges: DiagramEdge[]
  formats: string[]
  truncated: { snapshots: boolean; manifests: boolean; total_snapshots: number }
  errors: string[]
  format_version: number
}

export interface AssistantSource { label: string; path: string }
export interface AssistantToolCall { tool: string; args?: Record<string, unknown>; ok?: boolean; error?: string }
export interface AssistantAnswer {
  answer: string
  mode: 'rules' | 'llm'
  intent: string
  sources: AssistantSource[]
  followups: string[]
  assumptions: string[]
  facts: Record<string, unknown>
  tool_trace?: AssistantToolCall[]
  provider?: string | null
  model?: string | null
  rules_answer?: string
  llm_error?: string
}
export interface AssistantStatus { mode: 'rules' | 'llm'; model: string | null; provider?: string | null; note: string }
export interface ChatTurn { role: 'user' | 'assistant'; content: string }

export const fileTreeApi = {
  diagram: (ref: string, o: { snapshots?: number; metadataVersions?: number } = {}) =>
    get<LayoutGraph>(`${t(ref)}/file-tree/diagram`, { snapshots: o.snapshots ?? 6, metadata_versions: o.metadataVersions ?? 3 }),
  children: (ref: string, o: { node?: string | null; snapshotId?: string | null; offset?: number; limit?: number }) =>
    get<FileTreePage>(`${t(ref)}/file-tree`, { node: o.node ?? undefined, snapshot_id: o.snapshotId ?? undefined, offset: o.offset ?? 0, limit: o.limit ?? 100 }),
}

export const assistantApi = {
  status: (ref: string) => get<AssistantStatus>(`${t(ref)}/assistant/status`),
  ask: (ref: string, message: string, history: ChatTurn[], snapshotId?: string | null) =>
    post<AssistantAnswer>(`${t(ref)}/assistant`, { message, history: history.slice(-10), snapshot_id: snapshotId ?? undefined }),
}

/** Maps a file-tree node id to the id understood by GET /raw (decoded Avro / metadata JSON). */
export function rawNodeFor(id: string): string | null {
  if (id === 'meta') return 'metadata-json'
  if (id.startsWith('ml:')) return `mlist:${id.slice(3)}`
  if (id.startsWith('mf:')) return `manifest:${id.slice(3)}`
  if (id.startsWith('file:')) {
    const rest = id.slice(5)
    const i = rest.indexOf(':', rest.indexOf(':') + 1)
    return i > 0 ? `file:${rest.slice(i + 1)}` : null
  }
  return null
}
