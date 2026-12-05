import * as React from 'react'
import { useSearchParams } from 'react-router-dom'
import { Panel, PanelGroup, PanelResizeHandle, type ImperativePanelHandle } from 'react-resizable-panels'
import {
  BarChart3, Boxes, ClipboardList, Database, File, FileText, GitCommit, Layers, ListTree, PanelLeft, PanelRight, ScrollText, Settings, Sigma, SlidersHorizontal, Tag, Trash2,
} from 'lucide-react'
import { tablesApi } from '@/api'
import type { MetadataNode, StorageNode } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { CopyLinkButton } from '@/components/common/blocks'
import { EmptyState } from '@/components/common/feedback'
import { VirtualTree } from '@/components/tree/VirtualTree'
import { useLazyTree } from '@/components/tree/useLazyTree'
import { NodeDetails } from '@/features/metadata/NodeDetails'
import { RawInspector } from '@/features/metadata/RawInspector'
import { StorageGate } from '@/features/storage/StorageGate'
import { StoragePathDetail } from '@/features/storage/StoragePathDetail'
import { StorageTree } from '@/features/storage/StorageTree'
import { tableSupports, useTableOverview, useTableRef } from '@/hooks/useTable'
import { clamp, parseIntOr } from '@/lib/utils'
import { useSelectionStore, useUiStore } from '@/stores'
import FileTreePage from './FileTreePage'

const KIND_ICON: Record<string, React.ReactNode> = {
  table: <Database className="h-4 w-4 text-primary" />, metadata: <ListTree className="h-4 w-4 text-primary" />, 'metadata-json': <FileText className="h-4 w-4" />,
  schemas: <Layers className="h-4 w-4 text-info" />, schema: <Layers className="h-4 w-4 text-info" />, 'partition-specs': <SlidersHorizontal className="h-4 w-4 text-info" />,
  'partition-spec': <SlidersHorizontal className="h-4 w-4 text-info" />, 'sort-orders': <BarChart3 className="h-4 w-4 text-info" />, 'sort-order': <BarChart3 className="h-4 w-4 text-info" />,
  snapshots: <GitCommit className="h-4 w-4 text-success" />, snapshot: <GitCommit className="h-4 w-4 text-success" />, 'manifest-list': <ScrollText className="h-4 w-4 text-warning" />,
  manifest: <ClipboardList className="h-4 w-4 text-warning" />, 'manifest-entries': <ListTree className="h-4 w-4 text-warning" />, 'data-file': <File className="h-4 w-4 text-primary" />,
  'delete-file': <Trash2 className="h-4 w-4 text-destructive" />, refs: <Tag className="h-4 w-4" />, 'ref-branch': <Tag className="h-4 w-4 text-primary" />, 'ref-tag': <Tag className="h-4 w-4 text-info" />,
  statistics: <Sigma className="h-4 w-4" />, 'statistics-file': <Sigma className="h-4 w-4" />, properties: <Settings className="h-4 w-4" />, property: <Settings className="h-4 w-4" />,
  'snapshot-log': <ScrollText className="h-4 w-4" />, 'metadata-log': <ScrollText className="h-4 w-4" />,
}

const getId = (n: MetadataNode) => n.id
const hasChildren = (n: MetadataNode) => n.has_children

function LogicalTree({ tableRef, loadedAt, selectedId, onSelect }: { tableRef: string; loadedAt?: number; selectedId: string | null; onSelect: (n: MetadataNode) => void }) {
  const tree = useLazyTree<MetadataNode>({
    getId, hasChildren, initialExpanded: ['table', 'metadata'], resetKey: `${tableRef}|${loadedAt}`,
    fetchChildren: async (parentId, offset) => {
      const r = await tablesApi.tree(tableRef, parentId ?? undefined, offset, 200)
      return { nodes: r.nodes, hasMore: r.has_more }
    },
  })
  return (
    <VirtualTree<MetadataNode>
      rows={tree.rows} ariaLabel="Logical metadata tree" selectedId={selectedId} onSelect={(n) => onSelect(n)}
      onToggle={tree.toggle} onExpand={tree.expand} onCollapse={tree.collapse} onLoadMore={tree.loadMore} onRetry={tree.retry}
      renderNode={(n) => (
        <span className="flex min-w-0 items-center gap-1.5">
          {KIND_ICON[n.kind] ?? <Boxes className="h-4 w-4" />}
          <span className="truncate" title={n.label}>{n.label}</span>
          {n.count != null && <span className="text-[11px] text-muted-foreground">({n.count})</span>}
          {n.badges.slice(0, 3).map((b) => <Badge key={b} variant={b === 'current' ? 'success' : 'outline'}>{b}</Badge>)}
        </span>
      )}
    />
  )
}

type ExplorerView = 'structure' | 'lineage' | 'diagram'

export default function MetadataExplorerPage() {
  const ref = useTableRef()
  const overview = useTableOverview(ref)
  const [sp, setSp] = useSearchParams()
  const supportsStructure = tableSupports(overview.data?.table, ['metadata_tree'])
  const supportsFiles = tableSupports(overview.data?.table, ['files'])
  const requested = sp.get('view')
  const view: ExplorerView = requested === 'structure' || requested === 'lineage' || requested === 'diagram'
    ? requested
    : supportsStructure ? 'structure' : 'lineage'
  const available = view === 'structure' ? supportsStructure : supportsFiles

  const changeView = (value: string) => {
    if (value !== 'structure' && value !== 'lineage' && value !== 'diagram') return
    const next = new URLSearchParams(sp)
    next.set('view', value)
    setSp(next)
  }

  return (
    <Tabs value={view} onValueChange={changeView} className="flex h-full min-h-0 flex-col">
      <div className="border-b px-3 py-2">
        <TabsList aria-label="Metadata Explorer view" className="h-auto max-w-full flex-wrap">
          <TabsTrigger value="structure" disabled={!supportsStructure}>Table structure</TabsTrigger>
          <TabsTrigger value="lineage" disabled={!supportsFiles}>File lineage</TabsTrigger>
          <TabsTrigger value="diagram" disabled={!supportsFiles}>Diagram</TabsTrigger>
        </TabsList>
      </div>
      {!available ? (
        <div role="status" className="m-6 rounded-lg border border-dashed p-6 text-sm">This view is not supported for this table. Choose an available view.</div>
      ) : (
        <>
          <TabsContent value="structure" className="mt-0 min-h-0 flex-1"><TableStructure /></TabsContent>
          <TabsContent value="lineage" className="mt-0 min-h-0 flex-1"><FileTreePage view="lineage" /></TabsContent>
          <TabsContent value="diagram" className="mt-0 min-h-0 flex-1"><FileTreePage view="diagram" /></TabsContent>
        </>
      )}
    </Tabs>
  )
}

function TableStructure() {
  const ref = useTableRef()
  const overview = useTableOverview(ref)
  const [sp, setSp] = useSearchParams()
  const { leftSize, rightSize, leftCollapsed, rightCollapsed, treeMode, setSizes, setTreeMode } = useUiStore()
  const storedNode = useSelectionStore((s) => s.nodeByTable[ref] ?? null)
  const setStoredNode = useSelectionStore((s) => s.setNode)
  const nodeId = sp.get('node') ?? storedNode ?? 'table'
  const mode = (sp.get('mode') as 'logical' | 'storage' | null) ?? treeMode
  const storagePath = sp.get('path')
  const [pickedStorage, setPickedStorage] = React.useState<StorageNode | null>(null)
  const leftRef = React.useRef<ImperativePanelHandle>(null)
  const rightRef = React.useRef<ImperativePanelHandle>(null)

  // URL values win over persisted ones on first load (shared links reproduce the layout)
  const initial = React.useRef({ l: clamp(parseIntOr(sp.get('l'), leftSize), 8, 60), r: clamp(parseIntOr(sp.get('r'), rightSize), 8, 70) })
  React.useEffect(() => {
    if (sp.get('l') || sp.get('r')) setSizes({ leftSize: initial.current.l, rightSize: initial.current.r })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // keep the URL in sync (debounced for pane drags) so the view is a stable permalink
  React.useEffect(() => {
    const h = setTimeout(() => {
      const next = new URLSearchParams(sp)
      next.set('node', nodeId)
      next.set('mode', mode)
      next.set('l', String(Math.round(leftSize)))
      next.set('r', String(Math.round(rightSize)))
      if (next.toString() !== sp.toString()) setSp(next, { replace: true })
    }, 250)
    return () => clearTimeout(h)
  }, [nodeId, mode, leftSize, rightSize, sp, setSp])

  const select = (id: string) => {
    setStoredNode(ref, id)
    const next = new URLSearchParams(sp)
    next.set('node', id)
    setSp(next)
  }
  const setMode = (m: 'logical' | 'storage') => {
    setTreeMode(m)
    const next = new URLSearchParams(sp)
    next.set('mode', m)
    setSp(next)
  }
  const loadedAt = overview.data?.table.loaded_at_ms
  const rawNode = mode === 'logical' ? nodeId : null

  return (
    <div className="flex h-full min-h-[560px] flex-col">
      <div className="flex items-center gap-2 border-b px-3 py-1.5">
        <Button size="sm" variant="ghost" aria-pressed={!leftCollapsed} aria-label={leftCollapsed ? 'Show tree pane' : 'Hide tree pane'} onClick={() => (leftCollapsed ? leftRef.current?.expand() : leftRef.current?.collapse())}><PanelLeft className="h-4 w-4" /> Tree</Button>
        <div role="group" aria-label="Tree mode" className="inline-flex rounded-md border p-0.5 text-xs">
          {(['logical', 'storage'] as const).map((m) => <button key={m} type="button" aria-pressed={mode === m} onClick={() => setMode(m)} className={`rounded px-2.5 py-1 capitalize ${mode === m ? 'bg-primary text-primary-foreground' : 'hover:bg-accent'}`}>{m} tree</button>)}
        </div>
        <div className="ml-auto flex items-center gap-2">
          <CopyLinkButton label="Copy view link" />
          <Button size="sm" variant="ghost" aria-pressed={!rightCollapsed} aria-label={rightCollapsed ? 'Show JSON pane' : 'Hide JSON pane'} onClick={() => (rightCollapsed ? rightRef.current?.expand() : rightRef.current?.collapse())}>JSON <PanelRight className="h-4 w-4" /></Button>
        </div>
      </div>
      <PanelGroup direction="horizontal" className="min-h-0 flex-1">
        <Panel ref={leftRef} id="left" order={1} defaultSize={initial.current.l} minSize={12} collapsible collapsedSize={0} onResize={(s) => s > 0 && setSizes({ leftSize: s })} onCollapse={() => setSizes({ leftCollapsed: true })} onExpand={() => setSizes({ leftCollapsed: false })} className="min-w-0">
          <div className="h-full overflow-hidden bg-card" aria-label="Metadata tree pane">
            {mode === 'logical' ? (
              <LogicalTree tableRef={ref} loadedAt={loadedAt} selectedId={nodeId} onSelect={(n) => select(n.id)} />
            ) : (
              <div className="h-full overflow-auto p-1"><StorageGate tableRef={ref} compact>{() => (
                <StorageTree tableRef={ref} mode="compare" rootPath={overview.data?.table.location} revealPath={storagePath} selectedPath={pickedStorage?.path ?? storagePath} onSelect={(n) => setPickedStorage(n)} />
              )}</StorageGate></div>
            )}
          </div>
        </Panel>
        <PanelResizeHandle className="resize-handle" aria-label="Resize tree pane" />
        <Panel id="center" order={2} minSize={20} className="min-w-0">
          <div className="h-full overflow-auto p-4" aria-label="Selected object details">
            {mode === 'logical' ? <NodeDetails tableRef={ref} nodeId={nodeId} onSelectNode={select} /> : (
              pickedStorage || storagePath ? <StoragePathDetail tableRef={ref} node={pickedStorage ?? ({ type: 'file', name: storagePath!.split('/').pop() ?? '', path: storagePath!, kind: 'data', role: 'unknown', size: null, records: null, in_metadata: true, in_storage: null, partition: null, snapshot_count: null, recent: false })} />
                : <EmptyState title="Select a file or folder" description="Storage mode shows how folders and files in object storage relate to the metadata (live, historical, orphan, missing…)." />
            )}
          </div>
        </Panel>
        <PanelResizeHandle className="resize-handle" aria-label="Resize JSON pane" />
        <Panel ref={rightRef} id="right" order={3} defaultSize={initial.current.r} minSize={12} collapsible collapsedSize={0} onResize={(s) => s > 0 && setSizes({ rightSize: s })} onCollapse={() => setSizes({ rightCollapsed: true })} onExpand={() => setSizes({ rightCollapsed: false })} className="min-w-0">
          <div className="h-full bg-card" aria-label="Raw JSON inspector pane">
            {rawNode ? <RawInspector tableRef={ref} nodeId={rawNode} loadedAt={loadedAt} /> : <EmptyState title="Raw JSON" description="Switch to the logical tree to inspect raw metadata JSON." className="m-3" />}
          </div>
        </Panel>
      </PanelGroup>
    </div>
  )
}
