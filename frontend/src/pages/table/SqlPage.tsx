import * as React from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Download, ExternalLink, Info } from 'lucide-react'
import { sqlApi, teradataApi } from '@/api'
import type { DdlResult, SqlResult, SqlSnippet } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Field, Input, Select } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { CopyButton, PageHeader, Section } from '@/components/common/blocks'
import { ErrorPanel, LoadingBlock, QueryBoundary } from '@/components/common/feedback'
import { useConnections, useTableOverview, useTableRef } from '@/hooks/useTable'
import { toastApiError } from '@/lib/errors'
import { triggerDownload } from '@/lib/utils'
import { useSelectionStore } from '@/stores'

export function SnippetCard({ s }: { s: SqlSnippet }) {
  if (!s.available || !s.sql) {
    return (
      <div className="flex items-start gap-2 rounded-lg border border-dashed bg-muted/30 p-3 text-sm" data-feature={s.feature} data-available="false">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
        <div><p className="font-medium">{s.label} <Badge variant="muted">not available</Badge></p><p className="text-xs text-muted-foreground">{s.comment}</p></div>
      </div>
    )
  }
  return (
    <div className="rounded-lg border bg-card" data-feature={s.feature} data-available="true">
      <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2">
        <span className="font-medium">{s.label}</span>
        <Badge variant={s.verified ? 'success' : 'warning'}>{s.verified ? 'verified' : 'unverified'}</Badge>
        {s.source && <a href={s.source} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs text-primary hover:underline">source <ExternalLink className="h-3 w-3" /></a>}
        <span className="ml-auto flex gap-1">
          <CopyButton text={s.sql} label="Copy SQL" showLabel />
          {s.text && <CopyButton text={s.text} label="Copy with comments" showLabel />}
        </span>
      </div>
      <p className="px-3 pt-2 text-xs text-muted-foreground">{s.comment}</p>
      <pre className="m-3 overflow-auto rounded-md bg-muted p-3 font-mono text-xs" aria-label={`${s.label} SQL`}>{s.text ?? s.sql}</pre>
    </div>
  )
}

function TableSql({ tableRef }: { tableRef: string }) {
  const overview = useTableOverview(tableRef)
  const selected = useSelectionStore((s) => s.snapshotByTable[tableRef] ?? null)
  const engines = useQuery({ queryKey: ['sql', 'engines'], queryFn: sqlApi.engines })
  const [engine, setEngine] = React.useState('spark')
  const [refName, setRefName] = React.useState('')
  const [catalog, setCatalog] = React.useState('iceberg')
  const [datalake, setDatalake] = React.useState('')
  const refs = overview.data?.table.refs ?? []
  const snapshotId = refName ? refs.find((r) => r.name === refName)?.version_id : (selected ?? undefined)
  const sqlCatalog = engine === 'teradata' ? datalake.trim() : catalog.trim()
  const q = useQuery({ queryKey: ['table', tableRef, 'sql', engine, snapshotId, sqlCatalog], queryFn: () => sqlApi.generate(tableRef, engine, { snapshot_id: snapshotId, catalog: sqlCatalog }), enabled: engines.isSuccess && !!sqlCatalog })
  const names = Object.keys(engines.data?.engines ?? {})
  return (
    <div className="space-y-4">
      <QueryBoundary query={engines} rows={2}>{(e) => (
        <Tabs value={engine} onValueChange={setEngine}>
          <TabsList>{names.map((n) => <TabsTrigger key={n} value={n}>{e.engines[n].label}</TabsTrigger>)}</TabsList>
          <div className="mt-3 flex flex-wrap items-end gap-3">
            <Field label="Branch / tag" htmlFor="sq-ref" className="w-56"><Select id="sq-ref" value={refName} onChange={(ev) => setRefName(ev.target.value)}><option value="">{selected ? `Selected snapshot (${selected})` : 'Current snapshot'}</option>{refs.map((r) => <option key={r.name} value={r.name}>{r.kind}: {r.name} ({r.version_id})</option>)}</Select></Field>
            {engine === 'teradata' ? (
              <Field label="Teradata datalake name" htmlFor="sq-datalake" hint="Use the name from CREATE DATALAKE; it is not the OTF Lens connection name." className="w-72"><Input id="sq-datalake" value={datalake} onChange={(ev) => setDatalake(ev.target.value)} placeholder="Enter your Teradata datalake" /></Field>
            ) : (
              <Field label="Catalog name in SQL" htmlFor="sq-cat" className="w-48"><Input id="sq-cat" value={catalog} onChange={(ev) => setCatalog(ev.target.value)} /></Field>
            )}
          </div>
          {names.map((n) => (
            <TabsContent key={n} value={n} className="space-y-3">
              <p className="text-xs text-muted-foreground">Profiles v{e.profiles_version} ({e.source}). {e.engines[n].versions.map((v) => `${v.id}${v.note ? `: ${v.note}` : ''}`).join(' · ')}</p>
              {n === engine && (!sqlCatalog ? <p role="status" className="text-sm text-muted-foreground">Enter {engine === 'teradata' ? 'the Teradata datalake name' : 'a catalog name'} to generate SQL.</p> : q.isPending ? <LoadingBlock rows={4} /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : <SqlResultView r={q.data} />)}
            </TabsContent>
          ))}
        </Tabs>
      )}</QueryBoundary>
    </div>
  )
}

function SqlResultView({ r }: { r: SqlResult }) {
  return (
    <div className="space-y-3">
      <p className="text-sm">Generated for <b>{r.table}</b> · selected snapshot <span className="font-mono">{r.snapshot_id ?? 'current'}</span> · engine {r.engine_label}. A plain table read uses the current snapshot; only time-travel statements target the selected snapshot. OTF Lens never executes SQL.</p>
      {r.warnings.length > 0 && <ul role="note" className="list-disc rounded-md border border-warning/40 bg-warning/10 py-2 pl-7 pr-3 text-xs">{r.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
      <div className="space-y-3">{r.snippets.map((s, i) => <SnippetCard key={`${s.feature}-${i}`} s={s} />)}</div>
    </div>
  )
}

export function DdlResultView({ d }: { d: DdlResult }) {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={d.verified_template ? 'success' : 'warning'}>{d.verified_template ? 'verified template' : 'UNVERIFIED template'}</Badge>
        <span className="text-xs text-muted-foreground">release: {d.release} · templates: {d.templates_source}{d.template_source ? ` · ${d.template_source}` : ''}</span>
        <span className="ml-auto flex gap-1"><CopyButton text={d.script} label="Copy script" showLabel /><Button size="xs" variant="outline" onClick={() => triggerDownload('otflens-teradata-ddl.sql', d.script, 'text/sql')}><Download className="h-3 w-3" /> Download .sql</Button></span>
      </div>
      {d.warnings.length > 0 && <ul role="alert" className="list-disc rounded-md border border-warning/40 bg-warning/10 py-2 pl-7 pr-3 text-xs" aria-label="Validation warnings">{d.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
      <pre className="overflow-auto rounded-md bg-muted p-3 font-mono text-xs" aria-label="DDL preview">{d.script}</pre>
      <p className="text-xs text-muted-foreground">Preview only: credentials are placeholders (<code>&lt;SET_…&gt;</code>). Review against the official Teradata documentation before running anything.</p>
    </div>
  )
}

function DdlGenerator() {
  const conns = useConnections()
  const releases = useQuery({ queryKey: ['teradata', 'releases'], queryFn: teradataApi.releases })
  const [connId, setConnId] = React.useState('')
  const [release, setRelease] = React.useState('default')
  const [dl, setDl] = React.useState('')
  const [auth, setAuth] = React.useState('')
  const gen = useMutation({
    mutationFn: () => teradataApi.ddl({ connection_id: Number(connId || conns.data?.[0]?.id), release, datalake_name: dl || undefined, authorization_name: auth || undefined }),
    onError: (e) => toastApiError(e, 'Could not generate DDL'),
  })
  return (
    <div className="space-y-4">
      <Section title="Teradata DDL generator" description="Builds CREATE AUTHORIZATION / CREATE DATALAKE text from a saved connection. Secrets are never included.">
        <form className="grid gap-3 md:grid-cols-2" onSubmit={(e) => { e.preventDefault(); gen.mutate() }}>
          <Field label="Connection" htmlFor="dd-conn"><Select id="dd-conn" value={connId || (conns.data?.[0]?.id ?? '')} onChange={(e) => setConnId(e.target.value)}>{conns.data?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select></Field>
          <Field label="Teradata release" htmlFor="dd-rel"><Select id="dd-rel" value={release} onChange={(e) => setRelease(e.target.value)}><option value="default">default (unverified templates)</option>{releases.data?.releases.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</Select></Field>
          <Field label="Datalake name" htmlFor="dd-dl" hint="Optional; derived from the connection name"><Input id="dd-dl" value={dl} onChange={(e) => setDl(e.target.value)} /></Field>
          <Field label="Authorization name" htmlFor="dd-auth" hint="The generated DDL uses the same authorization for catalog and storage."><Input id="dd-auth" value={auth} onChange={(e) => setAuth(e.target.value)} /></Field>
          <div className="flex items-end"><Button type="submit" loading={gen.isPending} disabled={!conns.data?.length}>Generate preview</Button></div>
        </form>
      </Section>
      {gen.isError && <ErrorPanel error={gen.error} />}
      {gen.data && <DdlResultView d={gen.data} />}
    </div>
  )
}

export default function SqlPage() {
  const ref = useTableRef()
  return (
    <div className="space-y-4 p-4">
      <PageHeader title="SQL Generator" description="Engine-specific SQL built from this table's real metadata. Unverified templates are labelled; unavailable features are explained, never invented." />
      <Tabs defaultValue="table">
        <TabsList><TabsTrigger value="table">Table SQL</TabsTrigger><TabsTrigger value="ddl">Teradata DDL</TabsTrigger></TabsList>
        <TabsContent value="table"><TableSql tableRef={ref} /></TabsContent>
        <TabsContent value="ddl"><DdlGenerator /></TabsContent>
      </Tabs>
    </div>
  )
}
