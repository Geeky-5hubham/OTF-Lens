import type { CatalogType, Connection, ConnectionInput, StorageType } from '@/api/types'

export type FieldKind = 'text' | 'bool' | 'secret'
export interface FieldDef { key: string; label: string; kind: FieldKind; required?: boolean; placeholder?: string; hint?: string }

export const CATALOG_FIELDS: Record<CatalogType, FieldDef[]> = {
  rest: [
    { key: 'uri', label: 'REST catalog URI', kind: 'text', required: true, placeholder: 'https://catalog.example.com' },
    { key: 'warehouse', label: 'Warehouse', kind: 'text', placeholder: 's3://bucket/warehouse' },
    { key: 'token', label: 'Bearer token', kind: 'secret' },
    { key: 'credential', label: 'OAuth credential (client_id:client_secret)', kind: 'secret' },
  ],
  glue: [
    { key: 'region', label: 'AWS region', kind: 'text', placeholder: 'eu-west-1' },
    { key: 'catalog_id', label: 'Catalog (account) id', kind: 'text' },
    { key: 'profile', label: 'AWS profile (server side)', kind: 'text' },
    { key: 'access_key_id', label: 'Access key id', kind: 'secret' },
    { key: 'secret_access_key', label: 'Secret access key', kind: 'secret' },
    { key: 'session_token', label: 'Session token', kind: 'secret' },
  ],
  filesystem: [{ key: 'warehouse', label: 'Warehouse location', kind: 'text', required: true, placeholder: 's3://bucket/warehouse or file:///data/warehouse' }],
  path: [],
}

export const STORAGE_FIELDS: Record<StorageType, FieldDef[]> = {
  s3: [
    { key: 'region', label: 'Region', kind: 'text', placeholder: 'eu-west-1' },
    { key: 'endpoint_url', label: 'Custom endpoint (S3-compatible)', kind: 'text' },
    { key: 'path_style', label: 'Path-style addressing', kind: 'bool' },
    { key: 'role_arn', label: 'Assume role ARN', kind: 'text' },
    { key: 'access_key_id', label: 'Access key id', kind: 'secret' },
    { key: 'secret_access_key', label: 'Secret access key', kind: 'secret' },
    { key: 'session_token', label: 'Session token', kind: 'secret' },
  ],
  minio: [
    { key: 'endpoint_url', label: 'MinIO endpoint', kind: 'text', required: true, placeholder: 'https://minio.example.com:9000' },
    { key: 'region', label: 'Region', kind: 'text', placeholder: 'us-east-1' },
    { key: 'path_style', label: 'Path-style addressing', kind: 'bool' },
    { key: 'access_key_id', label: 'Access key id', kind: 'secret' },
    { key: 'secret_access_key', label: 'Secret access key', kind: 'secret' },
  ],
  local: [{ key: 'root', label: 'Root directory (allow-listed on the server)', kind: 'text', required: true, placeholder: '/data/warehouse' }],
}

export const SECRET_REF_RE = /^(env|secret|local):\/\/\S+$/

export interface SectionState {
  /** Plain (non-secret) values keyed by field key. */
  values: Record<string, string | boolean>
  /** Raw secrets typed by the user in this session; always starts empty, never loaded from the server. */
  secrets: Record<string, string>
  /** Secret references typed by the user (env://, secret://, local://). */
  refs: Record<string, string>
}
export interface ConnectionFormState {
  name: string
  description: string
  shared: boolean
  catalog_type: CatalogType
  catalog: SectionState
  storage_type: StorageType
  storage: SectionState
  prefixes: string
}

export const emptySection = (): SectionState => ({ values: {}, secrets: {}, refs: {} })

export function initialState(c?: Connection): ConnectionFormState {
  const split = (cfg: Record<string, unknown> | undefined, defs: FieldDef[]): SectionState => {
    const s = emptySection()
    const secretKeys = new Set(defs.filter((d) => d.kind === 'secret').map((d) => d.key))
    for (const [k, v] of Object.entries(cfg ?? {})) {
      if (k.endsWith('_ref')) continue
      if (secretKeys.has(k)) continue
      s.values[k] = typeof v === 'boolean' ? v : String(v ?? '')
    }
    return s
  }
  return {
    name: c?.name ?? '',
    description: c?.description ?? '',
    shared: c?.shared ?? false,
    catalog_type: c?.catalog_type ?? 'filesystem',
    catalog: split(c?.catalog_config, CATALOG_FIELDS[c?.catalog_type ?? 'filesystem']),
    storage_type: c?.storage_type ?? 's3',
    storage: split(c?.storage_config, STORAGE_FIELDS[c?.storage_type ?? 's3']),
    prefixes: (c?.allowed_prefixes ?? []).join('\n'),
  }
}

/** Existing server-side secret references for display only (e.g. secret://u1-demo-catalog-token-ab12cd). */
export function existingRefs(cfg: Record<string, unknown> | undefined): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(cfg ?? {})) if (k.endsWith('_ref') && typeof v === 'string') out[k.slice(0, -4)] = v
  return out
}

function sectionConfig(s: SectionState, defs: FieldDef[], retainFrom?: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  // keep unknown non-secret keys that the form does not edit, so an edit never drops them
  for (const [k, v] of Object.entries(retainFrom ?? {})) {
    if (!k.endsWith('_ref') && !defs.some((d) => d.key === k)) out[k] = v
  }
  for (const d of defs) {
    if (d.kind === 'secret') {
      const raw = s.secrets[d.key]
      if (raw) out[d.key] = raw // raw value: the server converts it to a secret:// reference
      const ref = s.refs[d.key]?.trim()
      if (ref) out[`${d.key}_ref`] = ref
    } else {
      const v = s.values[d.key]
      if (d.kind === 'bool') {
        if (typeof v === 'boolean') out[d.key] = v
      } else if (typeof v === 'string' && v.trim() !== '') out[d.key] = v.trim()
    }
  }
  return out
}

export function buildConnectionInput(s: ConnectionFormState, existing?: Connection): ConnectionInput {
  return {
    name: s.name.trim(),
    description: s.description.trim() || null,
    shared: s.shared,
    catalog_type: s.catalog_type,
    catalog_config: sectionConfig(s.catalog, CATALOG_FIELDS[s.catalog_type], existing && existing.catalog_type === s.catalog_type ? existing.catalog_config : undefined),
    storage_type: s.storage_type,
    storage_config: sectionConfig(s.storage, STORAGE_FIELDS[s.storage_type], existing && existing.storage_type === s.storage_type ? existing.storage_config : undefined),
    allowed_prefixes: s.prefixes.split(/[\n,]+/).map((x) => x.trim()).filter(Boolean),
  }
}

export function validateConnection(s: ConnectionFormState): Record<string, string> {
  const errs: Record<string, string> = {}
  if (!s.name.trim()) errs.name = 'Name is required'
  for (const [section, defs, state] of [['catalog', CATALOG_FIELDS[s.catalog_type], s.catalog], ['storage', STORAGE_FIELDS[s.storage_type], s.storage]] as const) {
    for (const d of defs) {
      if (d.required && !String(state.values[d.key] ?? '').trim()) errs[`${section}.${d.key}`] = `${d.label} is required`
      const ref = state.refs[d.key]?.trim()
      if (d.kind === 'secret' && ref && !SECRET_REF_RE.test(ref)) errs[`${section}.${d.key}_ref`] = 'Use a reference such as env://NAME, secret://name or local://path'
    }
  }
  if (s.catalog_type === 'path' && !s.prefixes.trim()) errs.prefixes = 'Path-only connections need at least one allowed storage prefix'
  return errs
}
