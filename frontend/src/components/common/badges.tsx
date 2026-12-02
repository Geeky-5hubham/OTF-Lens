import { Badge, type BadgeVariant } from '@/components/ui/badge'

export const OPERATION_COLORS: Record<string, string> = {
  append: '#16a34a', overwrite: '#d97706', delete: '#dc2626', replace: '#2563eb',
}
export const operationColor = (op: string | null | undefined) => OPERATION_COLORS[op ?? ''] ?? '#64748b'

const opVariant: Record<string, BadgeVariant> = { append: 'success', overwrite: 'warning', delete: 'destructive', replace: 'info' }
export const OperationBadge = ({ op }: { op: string | null | undefined }) => <Badge variant={opVariant[op ?? ''] ?? 'secondary'}>{op ?? 'unknown'}</Badge>

const sevVariant: Record<string, BadgeVariant> = { critical: 'destructive', high: 'destructive', medium: 'warning', low: 'info', info: 'muted' }
export const SeverityBadge = ({ severity }: { severity: string }) => <Badge variant={sevVariant[severity] ?? 'secondary'} className="uppercase">{severity}</Badge>

const roleVariant: Record<string, BadgeVariant> = {
  live: 'success', historical: 'info', orphan: 'warning', missing: 'destructive', outside_location: 'destructive',
  delete_file: 'warning', metadata_file: 'muted', statistics_file: 'muted', unknown: 'muted',
}
export const RoleBadge = ({ role }: { role: string }) => <Badge variant={roleVariant[role] ?? 'secondary'}>{role.replace(/_/g, ' ')}</Badge>

const entryVariant: Record<string, BadgeVariant> = { added: 'success', existing: 'muted', deleted: 'destructive' }
export const EntryStatusBadge = ({ status }: { status: string | null | undefined }) => <Badge variant={entryVariant[status ?? ''] ?? 'secondary'}>{status ?? '—'}</Badge>

export const FileTypeBadge = ({ type }: { type: string }) => (
  <Badge variant={type === 'data' ? 'default' : 'warning'}>{type.replace(/_/g, ' ')}</Badge>
)

const tdVariant: Record<string, BadgeVariant> = { supported: 'success', partial: 'warning', unsupported: 'destructive', unknown: 'muted' }
/** Renders exactly the status the API returned; an unrecognised value is shown verbatim rather than mapped. */
export const TdStatusBadge = ({ status }: { status: string }) => (
  <Badge variant={tdVariant[status] ?? 'outline'} data-status={status}>{status}</Badge>
)

export const RefBadge = ({ name, kind }: { name: string; kind?: string }) => (
  <Badge variant={kind === 'tag' ? 'info' : 'default'}>{kind === 'tag' ? 'tag' : 'branch'}: {name}</Badge>
)
