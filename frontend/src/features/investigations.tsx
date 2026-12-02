import * as React from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import { BookmarkPlus } from 'lucide-react'
import { investigationsApi } from '@/api'
import type { DiagnosticsReport, Investigation, InvestigationInput } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, Input, Textarea } from '@/components/ui/input'
import { Switch } from '@/components/ui/tabs'
import { toastApiError } from '@/lib/errors'
import { queryClient } from '@/lib/queryClient'
import { notify, useSelectionStore, usePermission } from '@/stores'

/** Snapshot of the user's current analysis context, stored with an investigation. */
export function captureInvestigation(tableRef: string, pathname: string, search: string): Omit<InvestigationInput, 'name' | 'notes' | 'shared'> {
  const sel = useSelectionStore.getState()
  const params = new URLSearchParams(search)
  const query: Record<string, string[]> = {}
  params.forEach((v, k) => { (query[k] ??= []).push(v) })
  const node = params.get('node') ?? sel.nodeByTable[tableRef] ?? null
  const comparisons: Record<string, unknown>[] = []
  if (params.get('from') && params.get('to')) comparisons.push({ type: 'snapshot_diff', from: params.get('from'), to: params.get('to') })
  if (params.get('mfrom') && params.get('mto')) comparisons.push({ type: 'metadata_diff', from: params.get('mfrom'), to: params.get('mto') })
  const diag = queryClient.getQueryData<DiagnosticsReport>(['table', tableRef, 'diagnostics', 'latest'])
  return {
    table_ref: tableRef,
    snapshot_id: params.get('snapshot') ?? sel.snapshotByTable[tableRef] ?? null,
    selected_nodes: node ? [node] : [],
    filters: { path: pathname, query },
    comparisons,
    diagnostics: diag ? {
      run_id: diag.run_id, overall: diag.health.overall, generated_at_ms: diag.generated_at_ms, stale: diag.stale ?? false,
      failed: diag.findings.filter((f) => f.status === 'fail').map((f) => f.finding_id),
    } : null,
  }
}

/** Where an investigation should take the user: the saved permalink (path + query), with selections restored. */
export function investigationTarget(inv: Investigation): string {
  const saved = inv.filters as { path?: string; query?: Record<string, string[]> }
  const base = `/t/${encodeURIComponent(inv.table_ref)}`
  const path = typeof saved.path === 'string' && saved.path.startsWith(base) ? saved.path : `${base}/metadata`
  const sp = new URLSearchParams()
  Object.entries(saved.query ?? {}).forEach(([k, vs]) => vs.forEach((v) => sp.append(k, v)))
  if (!sp.has('node') && inv.selected_nodes[0] && path.endsWith('/metadata')) sp.set('node', inv.selected_nodes[0])
  const s = sp.toString()
  return s ? `${path}?${s}` : path
}

export function restoreInvestigation(inv: Investigation): string {
  const sel = useSelectionStore.getState()
  sel.setSnapshot(inv.table_ref, inv.snapshot_id)
  if (inv.selected_nodes[0]) sel.setNode(inv.table_ref, inv.selected_nodes[0])
  return investigationTarget(inv)
}

export function SaveInvestigationDialog({ tableRef, open, onOpenChange, existing }: { tableRef: string; open: boolean; onOpenChange: (o: boolean) => void; existing?: Investigation }) {
  const loc = useLocation()
  const qc = useQueryClient()
  const canShare = usePermission('investigations:write')
  const [name, setName] = React.useState(existing?.name ?? '')
  const [notes, setNotes] = React.useState(existing?.notes ?? '')
  const [shared, setShared] = React.useState(existing?.shared ?? false)
  React.useEffect(() => { if (open) { setName(existing?.name ?? ''); setNotes(existing?.notes ?? ''); setShared(existing?.shared ?? false) } }, [open, existing])
  const save = useMutation({
    mutationFn: () => {
      const ctx = existing && loc.pathname.indexOf(`/t/${encodeURIComponent(tableRef)}`) !== 0
        ? { table_ref: existing.table_ref, snapshot_id: existing.snapshot_id, selected_nodes: existing.selected_nodes, filters: existing.filters, comparisons: existing.comparisons, diagnostics: existing.diagnostics }
        : captureInvestigation(tableRef, loc.pathname, loc.search)
      const body: InvestigationInput = { ...ctx, name: name.trim(), notes, shared }
      return existing ? investigationsApi.update(existing.id, body) : investigationsApi.create(body)
    },
    onSuccess: async () => { await qc.invalidateQueries({ queryKey: ['investigations'] }); notify.success(existing ? 'Investigation updated' : 'Investigation saved'); onOpenChange(false) },
    onError: (e) => toastApiError(e, 'Could not save investigation'),
  })
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader><DialogTitle>{existing ? 'Edit investigation' : 'Save investigation'}</DialogTitle><DialogDescription>Captures the current table, snapshot, selected node, filters, comparisons and diagnostics summary so you (or a teammate) can resume later.</DialogDescription></DialogHeader>
        <form onSubmit={(e) => { e.preventDefault(); if (name.trim()) save.mutate() }}>
          <DialogBody className="space-y-3">
            <Field label="Name" htmlFor="inv-name"><Input id="inv-name" autoFocus value={name} onChange={(e) => setName(e.target.value)} maxLength={200} /></Field>
            <Field label="Notes" htmlFor="inv-notes"><Textarea id="inv-notes" rows={5} className="font-sans" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="What are you looking into? What did you find?" /></Field>
            <div className="flex items-center gap-2"><Switch id="inv-shared" checked={shared} disabled={!canShare} onCheckedChange={setShared} /><label htmlFor="inv-shared" className="text-sm">Share with all users</label></div>
          </DialogBody>
          <DialogFooter><Button type="button" variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button><Button type="submit" loading={save.isPending} disabled={!name.trim()}>{existing ? 'Save changes' : 'Save'}</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

export function SaveInvestigationButton({ tableRef }: { tableRef: string }) {
  const [open, setOpen] = React.useState(false)
  const can = usePermission('investigations:write')
  if (!can) return null
  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}><BookmarkPlus className="h-3.5 w-3.5" /> Save investigation</Button>
      <SaveInvestigationDialog tableRef={tableRef} open={open} onOpenChange={setOpen} />
    </>
  )
}
