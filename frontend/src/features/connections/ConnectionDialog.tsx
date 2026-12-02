import * as React from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Eye, ShieldCheck } from 'lucide-react'
import { connectionsApi } from '@/api'
import type { CatalogType, Connection, StorageType } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, Input, Select, Textarea } from '@/components/ui/input'
import { Switch } from '@/components/ui/tabs'
import { ErrorPanel } from '@/components/common/feedback'
import { toastApiError } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { notify, usePermission } from '@/stores'
import {
  CATALOG_FIELDS, STORAGE_FIELDS, buildConnectionInput, existingRefs, initialState, validateConnection, type ConnectionFormState, type FieldDef, type SectionState,
} from './model'
import { TestResultPanel } from './Panels'

const STEPS = ['Basics', 'Catalog', 'Storage', 'Access & review'] as const

function SecretField({ def, id, section, onChange, existing, error }: {
  def: FieldDef; id: string; section: SectionState; onChange: (s: SectionState) => void; existing?: string; error?: string
}) {
  return (
    <div className="space-y-1.5 rounded-md border border-dashed p-2.5">
      <Field label={`${def.label} (secret)`} htmlFor={id}>
        {/* Always empty on load: stored secrets are never sent to the browser, only their references. */}
        <Input
          id={id} type="password" autoComplete="new-password" spellCheck={false} data-secret-input={def.key}
          placeholder={existing ? 'Leave blank to keep the stored secret' : 'Type the secret value'}
          value={section.secrets[def.key] ?? ''}
          onChange={(e) => onChange({ ...section, secrets: { ...section.secrets, [def.key]: e.target.value } })}
        />
      </Field>
      {existing && <p className="flex items-center gap-1 text-[11px] text-muted-foreground"><ShieldCheck className="h-3 w-3" /> Stored reference: <code className="font-mono">{existing}</code></p>}
      <Field label="…or use a secret reference" htmlFor={`${id}-ref`} error={error} hint="env://NAME, secret://name or local://path">
        <Input id={`${id}-ref`} placeholder="env://AWS_SECRET_ACCESS_KEY" value={section.refs[def.key] ?? ''} onChange={(e) => onChange({ ...section, refs: { ...section.refs, [def.key]: e.target.value } })} />
      </Field>
    </div>
  )
}

function SectionFields({ defs, prefix, section, onChange, existing, errors }: {
  defs: FieldDef[]; prefix: 'catalog' | 'storage'; section: SectionState; onChange: (s: SectionState) => void; existing: Record<string, string>; errors: Record<string, string>
}) {
  if (defs.length === 0) return <p className="text-sm text-muted-foreground">No catalog settings are needed. Tables are opened directly by storage path inside the allowed prefixes.</p>
  return (
    <div className="space-y-3">
      {defs.map((d) => {
        const id = `${prefix}-${d.key}`
        if (d.kind === 'secret') return <SecretField key={d.key} def={d} id={id} section={section} onChange={onChange} existing={existing[d.key]} error={errors[`${prefix}.${d.key}_ref`]} />
        if (d.kind === 'bool') {
          return (
            <div key={d.key} className="flex items-center gap-2">
              <Switch id={id} checked={section.values[d.key] === true} onCheckedChange={(v) => onChange({ ...section, values: { ...section.values, [d.key]: v } })} />
              <label htmlFor={id} className="text-sm">{d.label}</label>
            </div>
          )
        }
        return (
          <Field key={d.key} label={`${d.label}${d.required ? ' *' : ''}`} htmlFor={id} error={errors[`${prefix}.${d.key}`]}>
            <Input id={id} placeholder={d.placeholder} value={String(section.values[d.key] ?? '')} onChange={(e) => onChange({ ...section, values: { ...section.values, [d.key]: e.target.value } })} />
          </Field>
        )
      })}
    </div>
  )
}

export function ConnectionDialog({ open, onOpenChange, connection }: { open: boolean; onOpenChange: (o: boolean) => void; connection?: Connection }) {
  const qc = useQueryClient()
  const canShare = usePermission('connections:share')
  const canDraftTest = usePermission('connections:write')
  const [state, setState] = React.useState<ConnectionFormState>(() => initialState(connection))
  const [step, setStep] = React.useState(0)
  const [errors, setErrors] = React.useState<Record<string, string>>({})
  React.useEffect(() => { if (open) { setState(initialState(connection)); setStep(0); setErrors({}); test.reset() } // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, connection])

  const save = useMutation({
    mutationFn: () => {
      const body = buildConnectionInput(state, connection)
      return connection ? connectionsApi.update(connection.id, body) : connectionsApi.create(body)
    },
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['connections'] })
      notify.success(connection ? 'Connection updated' : 'Connection created')
      onOpenChange(false)
    },
    onError: (e) => toastApiError(e, 'Could not save connection'),
  })
  const test = useMutation({
    mutationFn: () => connectionsApi.testDraft(buildConnectionInput(state, connection)),
    onError: (e) => toastApiError(e, 'Test could not run'),
  })

  const set = <K extends keyof ConnectionFormState>(k: K, v: ConnectionFormState[K]) => setState((s) => ({ ...s, [k]: v }))
  const next = () => {
    const errs = validateConnection(state)
    const relevant = Object.fromEntries(Object.entries(errs).filter(([k]) => (step === 0 ? k === 'name' : step === 1 ? k.startsWith('catalog.') : step === 2 ? k.startsWith('storage.') : true)))
    setErrors(relevant)
    if (Object.keys(relevant).length === 0) setStep((s) => Math.min(STEPS.length - 1, s + 1))
  }
  const submit = () => {
    const errs = validateConnection(state)
    setErrors(errs)
    if (Object.keys(errs).length === 0) save.mutate()
    else setStep(errs.name ? 0 : Object.keys(errs).some((k) => k.startsWith('catalog')) ? 1 : Object.keys(errs).some((k) => k.startsWith('storage')) ? 2 : 3)
  }
  const catRefs = existingRefs(connection?.catalog_config)
  const stoRefs = existingRefs(connection?.storage_config)

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent side="right" className="w-[min(96vw,680px)]">
        <DialogHeader>
          <DialogTitle>{connection ? `Edit connection “${connection.name}”` : 'New connection'}</DialogTitle>
          <DialogDescription>Catalog and storage credentials are separate on purpose. Secrets you type are sent once and stored encrypted; only references are ever shown again.</DialogDescription>
        </DialogHeader>
        <ol className="flex gap-1 border-b px-5 py-2 text-xs" aria-label="Steps">
          {STEPS.map((s, i) => (
            <li key={s} className="flex-1">
              <button type="button" onClick={() => setStep(i)} aria-current={i === step ? 'step' : undefined} className={cn('w-full rounded px-2 py-1 text-left', i === step ? 'bg-primary/15 font-semibold text-primary' : 'text-muted-foreground hover:bg-accent')}>{i + 1}. {s}</button>
            </li>
          ))}
        </ol>
        <DialogBody className="space-y-4">
          {step === 0 && (
            <>
              <Field label="Name *" htmlFor="c-name" error={errors.name}><Input id="c-name" autoFocus value={state.name} onChange={(e) => set('name', e.target.value)} /></Field>
              <Field label="Description" htmlFor="c-desc"><Textarea id="c-desc" className="font-sans" value={state.description} onChange={(e) => set('description', e.target.value)} /></Field>
              <div className="flex items-center gap-2">
                <Switch id="c-shared" checked={state.shared} disabled={!canShare} onCheckedChange={(v) => set('shared', v)} />
                <label htmlFor="c-shared" className="text-sm">Share with all users</label>
                {!canShare && <Badge variant="muted">requires connection manager</Badge>}
              </div>
            </>
          )}
          {step === 1 && (
            <>
              <Field label="Catalog type" htmlFor="c-ctype"><Select id="c-ctype" value={state.catalog_type} onChange={(e) => { const t = e.target.value as CatalogType; setState((s) => ({ ...s, catalog_type: t, catalog: { values: {}, secrets: {}, refs: {} } })) }}>
                <option value="rest">Iceberg REST catalog</option><option value="glue">AWS Glue</option><option value="filesystem">Filesystem warehouse</option><option value="path">Path-only (no catalog)</option>
              </Select></Field>
              <SectionFields defs={CATALOG_FIELDS[state.catalog_type]} prefix="catalog" section={state.catalog} onChange={(s) => set('catalog', s)} existing={connection?.catalog_type === state.catalog_type ? catRefs : {}} errors={errors} />
            </>
          )}
          {step === 2 && (
            <>
              <Field label="Storage type" htmlFor="c-stype"><Select id="c-stype" value={state.storage_type} onChange={(e) => { const t = e.target.value as StorageType; setState((s) => ({ ...s, storage_type: t, storage: { values: {}, secrets: {}, refs: {} } })) }}>
                <option value="s3">Amazon S3 / S3-compatible</option><option value="minio">MinIO</option><option value="local">Local filesystem</option>
              </Select></Field>
              <SectionFields defs={STORAGE_FIELDS[state.storage_type]} prefix="storage" section={state.storage} onChange={(s) => set('storage', s)} existing={connection?.storage_type === state.storage_type ? stoRefs : {}} errors={errors} />
            </>
          )}
          {step === 3 && (
            <>
              <Field label="Allowed storage prefixes" htmlFor="c-prefix" error={errors.prefixes} hint="One per line. Reads are restricted to these prefixes (plus the catalog warehouse). Example: s3://bucket/warehouse/">
                <Textarea id="c-prefix" rows={4} value={state.prefixes} onChange={(e) => set('prefixes', e.target.value)} />
              </Field>
              <div className="rounded-md border bg-muted/40 p-3 text-xs">
                <p className="mb-1 flex items-center gap-1 font-medium"><Eye className="h-3.5 w-3.5" /> Review</p>
                <p>{state.name || '(unnamed)'} · catalog <b>{state.catalog_type}</b> · storage <b>{state.storage_type}</b> · {state.shared ? 'shared' : 'private'}</p>
              </div>
              <div className="space-y-2">
                <Button variant="outline" onClick={() => { const errs = validateConnection(state); setErrors(errs); if (!Object.keys(errs).length) test.mutate() }} loading={test.isPending} disabled={!canDraftTest}>Test this configuration</Button>
                {!canDraftTest && <p className="text-xs text-muted-foreground">Testing unsaved configurations requires the connection manager role. Save first, then use “Test” on the list.</p>}
                {test.isError && <ErrorPanel error={test.error} />}
                {test.data && <TestResultPanel result={test.data} />}
              </div>
            </>
          )}
          {save.isError && <ErrorPanel error={save.error} />}
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
          {step > 0 && <Button variant="outline" onClick={() => setStep((s) => s - 1)}>Back</Button>}
          {step < STEPS.length - 1 ? <Button onClick={next}>Next</Button> : <Button onClick={submit} loading={save.isPending}>{connection ? 'Save changes' : 'Create connection'}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
