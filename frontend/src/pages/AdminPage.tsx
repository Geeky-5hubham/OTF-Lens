import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bell, FileCog, History, Settings2, Users } from 'lucide-react'
import { adminApi, adminUsersApi, alertsApi } from '@/api'
import type { AdminSettings, AdminUser, AlertRule } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Field, Input, Select, Textarea } from '@/components/ui/input'
import { Switch, Tabs, TabsContent, TabsList, TabsTrigger, Checkbox } from '@/components/ui/tabs'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { PageHeader, Section } from '@/components/common/blocks'
import { ErrorPanel, QueryBoundary } from '@/components/common/feedback'
import { Pager } from '@/components/common/Pager'
import { SimpleTable } from '@/components/common/SimpleTable'
import { JsonViewer } from '@/components/json/JsonViewer'
import { tableLabelFromRef, useFavorites, useRecents } from '@/hooks/useTable'
import { toastApiError } from '@/lib/errors'
import { formatIso } from '@/lib/utils'
import { notify, useAuthStore, useUiStore } from '@/stores'

// ---------------------------------------------------------------- users
const PASSWORD_RE = /^(?=.*[A-Za-z])(?=.*\d).{10,}$/
export const passwordProblem = (p: string): string | null => (PASSWORD_RE.test(p) ? null : 'Password must be at least 10 characters and contain letters and digits')

function UsersTab() {
  const qc = useQueryClient()
  const me = useAuthStore((s) => s.user)
  const q = useQuery({ queryKey: ['admin', 'users'], queryFn: () => adminUsersApi.list() })
  const [form, setForm] = React.useState({ username: '', password: '', role: 'viewer', display_name: '', email: '' })
  const [reset, setReset] = React.useState<{ u: AdminUser; pw: string } | null>(null)
  const inv = () => qc.invalidateQueries({ queryKey: ['admin', 'users'] })
  const create = useMutation({
    mutationFn: () => adminApi.createUser({ ...form, display_name: form.display_name || undefined, email: form.email || undefined }),
    onSuccess: async () => { await inv(); notify.success('User created', form.username); setForm({ username: '', password: '', role: 'viewer', display_name: '', email: '' }) },
    onError: (e) => toastApiError(e, 'Could not create user'),
  })
  const patch = useMutation({
    mutationFn: (v: { id: number; body: { role?: string; is_active?: boolean; password?: string } }) => adminApi.patchUser(v.id, v.body),
    onSuccess: async () => { await inv(); notify.success('User updated') },
    onError: (e) => toastApiError(e, 'Could not update user'),
  })
  const pwErr = form.password ? passwordProblem(form.password) : null
  return (
    <div className="space-y-4">
      <Section title="Create local user">
        <form className="grid gap-3 md:grid-cols-3" onSubmit={(e) => { e.preventDefault(); if (!pwErr) create.mutate() }}>
          <Field label="Username" htmlFor="u-name"><Input id="u-name" required pattern="[A-Za-z0-9_.@-]{3,120}" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} /></Field>
          <Field label="Password" htmlFor="u-pw" error={pwErr}><Input id="u-pw" type="password" autoComplete="new-password" required value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /></Field>
          <Field label="Role" htmlFor="u-role"><Select id="u-role" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>{(q.data?.roles ?? ['viewer', 'analyst', 'connection_manager', 'admin']).map((r) => <option key={r}>{r}</option>)}</Select></Field>
          <Field label="Display name" htmlFor="u-dn"><Input id="u-dn" value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} /></Field>
          <Field label="Email" htmlFor="u-em"><Input id="u-em" type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field>
          <div className="flex items-end"><Button type="submit" loading={create.isPending} disabled={!!pwErr || !form.username}>Create user</Button></div>
        </form>
      </Section>
      <Section title="Users">
        <QueryBoundary query={q} rows={3}>{(d) => (
          <SimpleTable caption="Users" rows={d.items} rowKey={(u) => u.id} columns={[
            { key: 'u', header: 'User', cell: (u) => <span><b>{u.username}</b>{u.display_name && <span className="block text-muted-foreground">{u.display_name}</span>}</span> },
            { key: 's', header: 'Source', cell: (u) => <Badge variant="outline">{u.auth_source}</Badge> },
            { key: 'r', header: 'Role', cell: (u) => <Select aria-label={`Role of ${u.username}`} className="h-8 w-44 text-xs" value={u.role} disabled={u.id === me?.id} onChange={(e) => patch.mutate({ id: u.id, body: { role: e.target.value } })}>{d.roles.map((r) => <option key={r}>{r}</option>)}</Select> },
            { key: 'a', header: 'Active', cell: (u) => <Switch aria-label={`Active: ${u.username}`} checked={u.is_active} disabled={u.id === me?.id} onCheckedChange={(v) => patch.mutate({ id: u.id, body: { is_active: v } })} /> },
            { key: 'l', header: 'Last login', cell: (u) => formatIso(u.last_login_at) },
            { key: 'p', header: '', cell: (u) => u.auth_source === 'local' ? <Button size="xs" variant="outline" onClick={() => setReset({ u, pw: '' })}>Reset password</Button> : null },
          ]} />
        )}</QueryBoundary>
        <p className="mt-2 text-xs text-muted-foreground">You cannot change your own role or deactivate yourself.</p>
      </Section>
      {reset && (
        <ConfirmDialog open onOpenChange={(o) => !o && setReset(null)} title={`Reset password for ${reset.u.username}`} confirmLabel="Reset password" loading={patch.isPending}
          description={<div className="space-y-2"><Field label="New password" htmlFor="rp-pw" error={reset.pw ? passwordProblem(reset.pw) : null}><Input id="rp-pw" type="password" autoComplete="new-password" value={reset.pw} onChange={(e) => setReset({ ...reset, pw: e.target.value })} /></Field></div>}
          onConfirm={async () => { if (passwordProblem(reset.pw)) return; await patch.mutateAsync({ id: reset.u.id, body: { password: reset.pw } }); setReset(null) }} />
      )}
    </div>
  )
}

// ---------------------------------------------------------------- settings
const LIMIT_KEYS = ['max_row_preview', 'max_download_bytes', 'query_timeout_seconds', 'cache_ttl_seconds', 'worker_concurrency', 'max_page_size', 'default_page_size', 'audit_retention_days', 'manifest_read_concurrency'] as const

export function validateSettings(limits: Record<string, string>, thresholds: Record<string, string>, bounds: Record<string, [number, number]>, scoring: string): Record<string, string> {
  const errs: Record<string, string> = {}
  for (const k of LIMIT_KEYS) {
    const v = limits[k]
    const n = Number(v)
    const [lo, hi] = bounds[k] ?? [0, Number.MAX_SAFE_INTEGER]
    if (v === '' || !Number.isInteger(n) || n < lo || n > hi) errs[k] = `Must be an integer between ${lo} and ${hi}`
  }
  for (const [k, v] of Object.entries(thresholds)) if (v === '' || !Number.isFinite(Number(v)) || Number(v) < 0) errs[`t.${k}`] = 'Must be a non-negative number'
  try {
    const s = JSON.parse(scoring || '{}')
    if (s === null || typeof s !== 'object' || Array.isArray(s)) errs.scoring = 'Scoring must be a JSON object'
  } catch { errs.scoring = 'Scoring is not valid JSON' }
  return errs
}

function SettingsForm({ s }: { s: AdminSettings }) {
  const qc = useQueryClient()
  const [limits, setLimits] = React.useState<Record<string, string>>(() => Object.fromEntries(LIMIT_KEYS.map((k) => [k, String(s[k])])))
  const [thr, setThr] = React.useState<Record<string, string>>(() => Object.fromEntries(Object.entries(s.thresholds).map(([k, v]) => [k, String(v)])))
  const [scoring, setScoring] = React.useState(JSON.stringify(s.scoring ?? {}, null, 2))
  const errs = validateSettings(limits, thr, s.bounds, scoring)
  const save = useMutation({
    mutationFn: () => adminApi.saveSettings({ ...Object.fromEntries(LIMIT_KEYS.map((k) => [k, Number(limits[k])])), thresholds: Object.fromEntries(Object.entries(thr).map(([k, v]) => [k, Number(v)])), scoring: JSON.parse(scoring || '{}') }),
    onSuccess: async () => { await qc.invalidateQueries({ queryKey: ['admin', 'settings'] }); await qc.invalidateQueries({ queryKey: ['capabilities'] }); notify.success('Settings saved') },
    onError: (e) => toastApiError(e, 'Settings were rejected'),
  })
  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (!Object.keys(errs).length) save.mutate() }}>
      <Section title="Limits" description="Bounds are enforced by the server.">
        <div className="grid gap-3 md:grid-cols-3">{LIMIT_KEYS.map((k) => (
          <Field key={k} label={k.replace(/_/g, ' ')} htmlFor={`l-${k}`} error={errs[k]} hint={s.bounds[k] ? `${s.bounds[k][0]} – ${s.bounds[k][1]}` : undefined}><Input id={`l-${k}`} type="number" value={limits[k]} onChange={(e) => setLimits({ ...limits, [k]: e.target.value })} /></Field>
        ))}</div>
      </Section>
      <Section title="Diagnostic thresholds" description="Drive findings and the health score.">
        <div className="grid gap-3 md:grid-cols-4">{Object.keys(thr).map((k) => (
          <Field key={k} label={k.replace(/_/g, ' ')} htmlFor={`t-${k}`} error={errs[`t.${k}`]}><Input id={`t-${k}`} type="number" step="any" value={thr[k]} onChange={(e) => setThr({ ...thr, [k]: e.target.value })} /></Field>
        ))}</div>
      </Section>
      <Section title="Scoring overrides (JSON)" description="Leave {} to use the documented defaults."><Field label="Scoring" htmlFor="scoring" error={errs.scoring}><Textarea id="scoring" rows={6} value={scoring} onChange={(e) => setScoring(e.target.value)} /></Field></Section>
      <Button type="submit" loading={save.isPending} disabled={Object.keys(errs).length > 0}>Save settings</Button>
    </form>
  )
}

// ---------------------------------------------------------------- audit
function AuditTab() {
  const qc = useQueryClient()
  const [action, setAction] = React.useState('')
  const [username, setUsername] = React.useState('')
  const [applied, setApplied] = React.useState({ action: '', username: '' })
  const [offset, setOffset] = React.useState(0)
  const [limit, setLimit] = React.useState(50)
  const [prune, setPrune] = React.useState(false)
  const q = useQuery({ queryKey: ['admin', 'audit', applied, offset, limit], queryFn: () => adminApi.audit({ action: applied.action || undefined, username: applied.username || undefined, offset, limit }), placeholderData: (p) => p })
  const pr = useMutation({
    mutationFn: adminApi.prune,
    onSuccess: async (r) => { notify.success('Audit log pruned', `${r.deleted} entries older than ${formatIso(r.cutoff)} removed`); setPrune(false); await qc.invalidateQueries({ queryKey: ['admin', 'audit'] }) },
    onError: (e) => toastApiError(e, 'Prune failed'),
  })
  return (
    <div className="space-y-3">
      <form className="flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); setApplied({ action, username }); setOffset(0) }}>
        <Field label="Action prefix" htmlFor="au-a"><Input id="au-a" placeholder="auth., connection., admin." value={action} onChange={(e) => setAction(e.target.value)} /></Field>
        <Field label="User" htmlFor="au-u"><Input id="au-u" value={username} onChange={(e) => setUsername(e.target.value)} /></Field>
        <Button type="submit" variant="outline">Filter</Button>
        <Button type="button" variant="ghost" className="ml-auto text-destructive" onClick={() => setPrune(true)}>Apply retention policy…</Button>
      </form>
      <QueryBoundary query={q} rows={5}>{(d) => (
        <div className="space-y-2">
          <SimpleTable caption="Audit log" dense rows={d.items} rowKey={(a) => a.id} empty="No audit entries match." columns={[
            { key: 't', header: 'Time', cell: (a) => formatIso(a.ts) }, { key: 'u', header: 'User', cell: (a) => a.user ?? '—' }, { key: 'a', header: 'Action', cell: (a) => <span className="font-mono">{a.action}</span> },
            { key: 'tg', header: 'Target', cell: (a) => <span className="break-all font-mono">{a.target_type ? `${a.target_type}: ` : ''}{a.target ?? ''}</span> }, { key: 'ip', header: 'IP', cell: (a) => a.ip ?? '—' },
            { key: 'c', header: 'Correlation', cell: (a) => <span className="font-mono">{a.correlation_id ?? '—'}</span> },
            { key: 'd', header: 'Details', cell: (a) => (Object.keys(a.details).length ? <details><summary className="cursor-pointer text-primary">view</summary><pre className="max-w-xs overflow-auto text-[10px]">{JSON.stringify(a.details, null, 1)}</pre></details> : '—') },
          ]} />
          <Pager offset={offset} limit={limit} total={d.total} onChange={setOffset} onLimitChange={(l) => { setLimit(l); setOffset(0) }} limits={[25, 50, 100, 200]} loading={q.isFetching} />
        </div>
      )}</QueryBoundary>
      <ConfirmDialog open={prune} onOpenChange={setPrune} destructive title="Prune audit log?" confirmLabel="Prune" loading={pr.isPending} description="Deletes audit entries older than the configured retention period. This cannot be undone." onConfirm={() => pr.mutate()} />
    </div>
  )
}

// ---------------------------------------------------------------- config documents
const DOCS = [{ id: 'teradata_compat', label: 'Teradata compatibility rules' }, { id: 'sql_profiles', label: 'SQL engine profiles' }, { id: 'ddl_templates', label: 'Teradata DDL templates' }]

function DocEditor() {
  const qc = useQueryClient()
  const [name, setName] = React.useState(DOCS[0].id)
  const q = useQuery({ queryKey: ['admin', 'doc', name], queryFn: () => adminApi.doc(name) })
  const [text, setText] = React.useState('')
  const [revert, setRevert] = React.useState(false)
  React.useEffect(() => { if (q.data) setText(q.data.text) }, [q.data])
  const save = useMutation({
    mutationFn: () => adminApi.saveDoc(name, text),
    onSuccess: async () => { await qc.invalidateQueries({ queryKey: ['admin', 'doc', name] }); notify.success('Document saved', 'Changes apply immediately — no restart needed.') },
  })
  const del = useMutation({
    mutationFn: () => adminApi.deleteDoc(name),
    onSuccess: async () => { setRevert(false); await qc.invalidateQueries({ queryKey: ['admin', 'doc', name] }); notify.success('Reverted to packaged default') },
    onError: (e) => toastApiError(e, 'Revert failed'),
  })
  const dirty = q.data ? text !== q.data.text : false
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Document" htmlFor="doc-name"><Select id="doc-name" className="w-72" value={name} onChange={(e) => setName(e.target.value)}>{DOCS.map((d) => <option key={d.id} value={d.id}>{d.label}</option>)}</Select></Field>
        {q.data && <Badge variant={q.data.source === 'packaged-default' ? 'muted' : 'info'}>source: {q.data.source}</Badge>}
        {dirty && <Badge variant="warning">unsaved changes</Badge>}
      </div>
      {q.isPending ? null : q.isError ? <ErrorPanel error={q.error} /> : (
        <>
          <Textarea aria-label={`${name} YAML`} rows={22} spellCheck={false} className="font-mono text-xs leading-5" value={text} onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Tab' && !e.shiftKey) { e.preventDefault(); const t = e.currentTarget; const s = t.selectionStart; setText(text.slice(0, s) + '  ' + text.slice(t.selectionEnd)); requestAnimationFrame(() => { t.selectionStart = t.selectionEnd = s + 2 }) } }} />
          <p className="text-xs text-muted-foreground">{text.split('\n').length} lines · YAML. The server validates structure on save and returns precise errors.</p>
          {save.isError && <ErrorPanel error={save.error} title="Validation failed — nothing was saved" />}
          <div className="flex gap-2"><Button onClick={() => save.mutate()} loading={save.isPending} disabled={!dirty}>Validate & save</Button><Button variant="outline" onClick={() => q.data && setText(q.data.text)} disabled={!dirty}>Discard edits</Button>
            <Button variant="ghost" className="ml-auto text-destructive" disabled={q.data?.source === 'packaged-default'} onClick={() => setRevert(true)}>Revert to packaged default…</Button></div>
        </>
      )}
      <ConfirmDialog open={revert} onOpenChange={setRevert} destructive title="Revert to the packaged default?" confirmLabel="Revert" loading={del.isPending} description="The administrator override is deleted and the document returns to the version shipped with OTF Lens." onConfirm={() => del.mutate()} />
    </div>
  )
}

// ---------------------------------------------------------------- alerts
const RULE_KINDS = [{ id: 'new_snapshot', l: 'New snapshot committed' }, { id: 'schema_change', l: 'Schema changed' }, { id: 'new_findings', l: 'New failing diagnostics' }, { id: 'threshold', l: 'Threshold crossed' }]
const METRICS = ['health_overall', 'small_file_ratio', 'snapshot_count', 'delete_file_count', 'data_file_count', 'manifest_count']

function AlertsTab() {
  const qc = useQueryClient()
  const recents = useRecents()
  const favs = useFavorites()
  const channels = useQuery({ queryKey: ['alerts', 'channels'], queryFn: () => alertsApi.channels() })
  const rules = useQuery({ queryKey: ['alerts', 'rules'], queryFn: () => alertsApi.rules() })
  const [offset, setOffset] = React.useState(0)
  const deliveries = useQuery({ queryKey: ['alerts', 'deliveries', offset], queryFn: () => alertsApi.deliveries(offset, 25), placeholderData: (p) => p })
  const [ch, setCh] = React.useState({ name: '', kind: 'slack', url: '' })
  const [rule, setRule] = React.useState({ name: '', table_ref: '', kind: 'new_snapshot', metric: 'health_overall', op: '<', value: '80', interval: '15', channels: [] as number[] })
  const [lastRun, setLastRun] = React.useState<Record<string, unknown> | null>(null)
  const [delChannel, setDelChannel] = React.useState<number | null>(null)
  const [delRule, setDelRule] = React.useState<AlertRule | null>(null)
  const inv = () => qc.invalidateQueries({ queryKey: ['alerts'] })
  const tables = new Map<string, string>()
  favs.data?.forEach((f) => tables.set(f.table_ref, f.label ?? tableLabelFromRef(f.table_ref)))
  recents.data?.forEach((f) => tables.set(f.table_ref, f.label ?? tableLabelFromRef(f.table_ref)))
  const activeTable = useUiStore((s) => s.activeTableRef)
  if (activeTable && !tables.has(activeTable)) tables.set(activeTable, tableLabelFromRef(activeTable))
  const createCh = useMutation({
    mutationFn: () => alertsApi.createChannel({ name: ch.name, kind: ch.kind, url: ch.url, enabled: true }),
    onSuccess: async () => { setCh({ name: '', kind: 'slack', url: '' }); await inv(); notify.success('Channel created', 'The webhook URL is stored encrypted and cannot be viewed again.') },
    onError: (e) => toastApiError(e, 'Could not create channel'),
  })
  const createRule = useMutation({
    mutationFn: () => alertsApi.createRule({ name: rule.name, table_ref: rule.table_ref, kind: rule.kind, config: rule.kind === 'threshold' ? { metric: rule.metric, op: rule.op, value: Number(rule.value) } : {}, channel_ids: rule.channels, interval_minutes: Number(rule.interval) || 15, enabled: true }),
    onSuccess: async () => { await inv(); notify.success('Alert rule created') },
    onError: (e) => toastApiError(e, 'Could not create rule'),
  })
  const run = useMutation({
    mutationFn: (v: { id: number; test: boolean }) => alertsApi.runRule(v.id, v.test),
    onSuccess: async (r) => { setLastRun(r); await inv() },
    onError: (e) => toastApiError(e, 'Rule run failed'),
  })
  const rmCh = useMutation({ mutationFn: (id: number) => alertsApi.deleteChannel(id), onSuccess: async () => { setDelChannel(null); await inv() }, onError: (e) => toastApiError(e, 'Delete failed') })
  const rmRule = useMutation({ mutationFn: (id: number) => alertsApi.deleteRule(id), onSuccess: async () => { setDelRule(null); await inv() }, onError: (e) => toastApiError(e, 'Delete failed') })
  return (
    <div className="space-y-4">
      <div className="grid gap-4 xl:grid-cols-2">
        <Section title="Channels" description="Webhook URLs are write-only: they are encrypted on save and never displayed.">
          <form className="mb-3 grid gap-2 md:grid-cols-3" onSubmit={(e) => { e.preventDefault(); createCh.mutate() }}>
            <Field label="Name" htmlFor="ch-n"><Input id="ch-n" required value={ch.name} onChange={(e) => setCh({ ...ch, name: e.target.value })} /></Field>
            <Field label="Kind" htmlFor="ch-k"><Select id="ch-k" value={ch.kind} onChange={(e) => setCh({ ...ch, kind: e.target.value })}><option value="slack">Slack</option><option value="teams">Microsoft Teams</option><option value="webhook">Generic webhook</option></Select></Field>
            <Field label="Webhook URL (write-only)" htmlFor="ch-u"><Input id="ch-u" type="password" autoComplete="off" required placeholder="https://hooks…" value={ch.url} onChange={(e) => setCh({ ...ch, url: e.target.value })} /></Field>
            <div className="md:col-span-3"><Button type="submit" size="sm" loading={createCh.isPending}>Add channel</Button></div>
          </form>
          <QueryBoundary query={channels} rows={2}>{(d) => <SimpleTable caption="Alert channels" dense empty="No channels." rows={d.items} rowKey={(c) => c.id} columns={[{ key: 'n', header: 'Name', cell: (c) => c.name }, { key: 'k', header: 'Kind', cell: (c) => <Badge variant="outline">{c.kind}</Badge> }, { key: 'r', header: 'URL', cell: (c) => <span className="font-mono text-[11px]">{c.url_ref ?? 'stored'}</span> }, { key: 'd', header: '', cell: (c) => <Button size="xs" variant="ghost" className="text-destructive" onClick={() => setDelChannel(c.id)}>Delete</Button> }]} />}</QueryBoundary>
        </Section>
        <Section title="New rule">
          <form className="grid gap-2 md:grid-cols-2" onSubmit={(e) => { e.preventDefault(); createRule.mutate() }}>
            <Field label="Name" htmlFor="rl-n"><Input id="rl-n" required value={rule.name} onChange={(e) => setRule({ ...rule, name: e.target.value })} /></Field>
            <Field label="Table" htmlFor="rl-t"><Select id="rl-t" required value={rule.table_ref} onChange={(e) => setRule({ ...rule, table_ref: e.target.value })}><option value="">Select…</option>{[...tables.entries()].map(([r, l]) => <option key={r} value={r}>{l}</option>)}</Select></Field>
            <Field label="Trigger" htmlFor="rl-k"><Select id="rl-k" value={rule.kind} onChange={(e) => setRule({ ...rule, kind: e.target.value })}>{RULE_KINDS.map((k) => <option key={k.id} value={k.id}>{k.l}</option>)}</Select></Field>
            <Field label="Check every (minutes)" htmlFor="rl-i"><Input id="rl-i" type="number" min={1} max={1440} value={rule.interval} onChange={(e) => setRule({ ...rule, interval: e.target.value })} /></Field>
            {rule.kind === 'threshold' && <>
              <Field label="Metric" htmlFor="rl-m"><Select id="rl-m" value={rule.metric} onChange={(e) => setRule({ ...rule, metric: e.target.value })}>{METRICS.map((m) => <option key={m}>{m}</option>)}</Select></Field>
              <div className="grid grid-cols-2 gap-2"><Field label="Operator" htmlFor="rl-o"><Select id="rl-o" value={rule.op} onChange={(e) => setRule({ ...rule, op: e.target.value })}>{['>', '>=', '<', '<='].map((o) => <option key={o}>{o}</option>)}</Select></Field><Field label="Value" htmlFor="rl-v"><Input id="rl-v" type="number" step="any" value={rule.value} onChange={(e) => setRule({ ...rule, value: e.target.value })} /></Field></div>
            </>}
            <fieldset className="md:col-span-2"><legend className="mb-1 text-xs font-medium text-muted-foreground">Notify channels</legend><div className="flex flex-wrap gap-3">{channels.data?.items.map((c) => <label key={c.id} className="flex items-center gap-1.5 text-xs"><Checkbox checked={rule.channels.includes(c.id)} onCheckedChange={(v) => setRule({ ...rule, channels: v === true ? [...rule.channels, c.id] : rule.channels.filter((x) => x !== c.id) })} aria-label={`Channel ${c.name}`} />{c.name}</label>)}{!channels.data?.items.length && <span className="text-xs text-muted-foreground">Create a channel first.</span>}</div></fieldset>
            <div className="md:col-span-2"><Button type="submit" size="sm" loading={createRule.isPending} disabled={!rule.table_ref || !rule.name}>Create rule</Button></div>
          </form>
        </Section>
      </div>
      <Section title="Rules">
        <QueryBoundary query={rules} rows={2}>{(d) => <SimpleTable caption="Alert rules" dense empty="No rules." rows={d.items} rowKey={(r) => r.id} columns={[
          { key: 'n', header: 'Name', cell: (r) => r.name }, { key: 't', header: 'Table', cell: (r) => tableLabelFromRef(r.table_ref) }, { key: 'k', header: 'Trigger', cell: (r) => <span>{r.kind}{r.kind === 'threshold' ? <span className="ml-1 font-mono text-[11px]">{String(r.config.metric)} {String(r.config.op)} {String(r.config.value)}</span> : null}</span> },
          { key: 'i', header: 'Every', cell: (r) => `${r.interval_minutes} min` }, { key: 'l', header: 'Last run', cell: (r) => formatIso(r.last_run_at) },
          { key: 'a', header: '', cell: (r) => <span className="flex gap-1"><Button size="xs" variant="outline" onClick={() => run.mutate({ id: r.id, test: false })}>Run now</Button><Button size="xs" variant="outline" onClick={() => run.mutate({ id: r.id, test: true })}>Send test</Button><Button size="xs" variant="ghost" className="text-destructive" onClick={() => setDelRule(r)}>Delete</Button></span> },
        ]} />}</QueryBoundary>
        {lastRun && <div className="mt-3 h-40 rounded border"><JsonViewer value={lastRun as never} title="Last rule run" filename="alert-run.json" /></div>}
      </Section>
      <Section title="Delivery log">
        <QueryBoundary query={deliveries} rows={2}>{(d) => (<div className="space-y-2"><SimpleTable caption="Alert deliveries" dense empty="No deliveries yet." rows={d.items} rowKey={(x) => x.id} columns={[
          { key: 't', header: 'Time', cell: (x) => formatIso(x.ts) }, { key: 'r', header: 'Rule', cell: (x) => x.rule_id ?? '—' }, { key: 'c', header: 'Channel', cell: (x) => x.channel_id ?? '—' },
          { key: 's', header: 'Status', cell: (x) => <Badge variant={x.status === 'sent' || x.status === 'ok' ? 'success' : 'destructive'}>{x.status}</Badge> }, { key: 'a', header: 'Attempts', align: 'right', cell: (x) => x.attempts }, { key: 'h', header: 'HTTP', cell: (x) => x.response_code ?? '—' }, { key: 'e', header: 'Error', cell: (x) => x.error ?? '—' },
        ]} /><Pager offset={offset} limit={25} total={offset + d.items.length + (d.items.length === 25 ? 1 : 0)} onChange={setOffset} loading={deliveries.isFetching} /></div>)}</QueryBoundary>
      </Section>
      <ConfirmDialog open={delChannel !== null} onOpenChange={(o) => !o && setDelChannel(null)} destructive title="Delete channel?" confirmLabel="Delete" loading={rmCh.isPending} description="Rules using this channel will stop notifying it." onConfirm={() => delChannel !== null && rmCh.mutate(delChannel)} />
      <ConfirmDialog open={!!delRule} onOpenChange={(o) => !o && setDelRule(null)} destructive title="Delete rule?" confirmLabel="Delete" loading={rmRule.isPending} description={`Rule “${delRule?.name}” and its schedule will be removed.`} onConfirm={() => delRule && rmRule.mutate(delRule.id)} />
    </div>
  )
}

export default function AdminPage() {
  const settings = useQuery({ queryKey: ['admin', 'settings'], queryFn: adminApi.settings })
  return (
    <div className="p-4">
      <PageHeader title="Administration" icon={<Settings2 className="h-5 w-5" />} description="Users, limits and thresholds, audit trail, rule documents and alerting. Only administrators can see this area." />
      <Tabs defaultValue="users">
        <TabsList className="flex-wrap"><TabsTrigger value="users"><Users className="h-3.5 w-3.5" /> Users</TabsTrigger><TabsTrigger value="settings"><Settings2 className="h-3.5 w-3.5" /> Settings</TabsTrigger><TabsTrigger value="audit"><History className="h-3.5 w-3.5" /> Audit log</TabsTrigger><TabsTrigger value="docs"><FileCog className="h-3.5 w-3.5" /> Config documents</TabsTrigger><TabsTrigger value="alerts"><Bell className="h-3.5 w-3.5" /> Alerts</TabsTrigger></TabsList>
        <TabsContent value="users"><UsersTab /></TabsContent>
        <TabsContent value="settings">{settings.isPending ? null : settings.isError ? <ErrorPanel error={settings.error} onRetry={() => void settings.refetch()} /> : <SettingsForm key={JSON.stringify(settings.data.thresholds) + settings.data.max_page_size} s={settings.data} />}</TabsContent>
        <TabsContent value="audit"><AuditTab /></TabsContent>
        <TabsContent value="docs"><DocEditor /></TabsContent>
        <TabsContent value="alerts"><AlertsTab /></TabsContent>
      </Tabs>
    </div>
  )
}
