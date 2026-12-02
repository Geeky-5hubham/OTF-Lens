import * as React from 'react'
import { Background, Controls, Handle, MarkerType, MiniMap, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { AlertTriangle, Database, FileJson } from 'lucide-react'
import type { DiagramManifest, DiagramManifestList, DiagramMetadataFile, DiagramStack, LayoutGraph } from '@/api/assistant'
import { operationColor } from '@/components/common/badges'
import { formatBytes, formatNumber, formatTs } from '@/lib/utils'
import { useUiStore } from '@/stores'
import { highlightFrom, layoutDiagram, type PlacedNode } from './layout'

interface NodeData extends Record<string, unknown> {
  placed: PlacedNode
  dim: boolean
  focused: boolean
  pickedSnapshot: string | null
  onFocus: (id: string) => void
}

const tag = (t: string) => <span className="rounded bg-muted px-1 text-[9px] font-bold tracking-wide text-muted-foreground">{t}</span>
const targetHandle = <Handle type="target" position={Position.Top} />
const sourceHandle = <Handle type="source" position={Position.Bottom} />
const ring = (focused: boolean) => (focused ? 'ring-2 ring-primary ring-offset-1 ring-offset-background' : '')

function CatalogNode({ data }: NodeProps<Node<NodeData>>) {
  return (
    <div className={`flex w-[170px] items-center justify-center gap-2 rounded-md border-2 border-foreground/70 bg-card px-2 py-2 text-xs font-semibold shadow-sm ${ring(data.focused)}`} style={{ opacity: data.dim ? 0.35 : 1 }} role="button" aria-label="Catalog pointer to the current metadata file">
      <Database className="h-4 w-4" aria-hidden />Catalog
      <span className="text-[10px] font-normal text-muted-foreground">current → </span>
      {sourceHandle}
    </div>
  )
}

function MetadataNode({ data }: NodeProps<Node<NodeData>>) {
  const f = data.placed.ref as DiagramMetadataFile
  const label = `Metadata file ${f.name}${f.current ? ' (current)' : ''}${f.missing ? ' (missing)' : ''}`
  return (
    <div className={`rounded-md border-2 bg-card px-2 py-1.5 text-[11px] shadow-sm ${f.missing ? 'border-dashed border-destructive bg-destructive/10' : f.current ? 'border-primary' : 'border-border'} ${ring(data.focused)}`}
      style={{ width: data.placed.width, opacity: data.dim ? 0.35 : 1 }} role="button" aria-label={label}>
      {targetHandle}
      <div className="flex items-center justify-between gap-1">
        <span className="flex items-center gap-1 font-semibold"><FileJson className="h-3.5 w-3.5 text-primary" aria-hidden />{f.version != null ? `v${f.version}` : 'metadata'}</span>
        <span className="flex items-center gap-1">{f.current && <span className="rounded-full bg-success px-1.5 text-[9px] font-bold text-success-foreground">CURRENT</span>}{tag('JSON')}</span>
      </div>
      <div className="truncate font-mono text-[10px] text-muted-foreground" title={f.path}>{f.name}</div>
      {f.missing ? (
        <div className="mt-1 flex items-center gap-1 text-destructive"><AlertTriangle className="h-3 w-3" aria-hidden />file missing in storage</div>
      ) : (
        <div className="mt-1.5 flex flex-wrap gap-1" aria-label="Snapshots in this metadata file">
          {f.snapshots.map((s) => {
            const color = operationColor(s.operation)
            const picked = s.snapshot_id === data.pickedSnapshot
            return (
              <button key={s.id} type="button" onClick={(e) => { e.stopPropagation(); data.onFocus(`ml:${s.snapshot_id}`) }}
                className="relative flex h-[38px] w-[38px] items-center justify-center rounded-full border-2 bg-background text-[11px] font-semibold"
                style={{ borderColor: color, boxShadow: picked ? `0 0 0 3px ${color}66` : undefined }}
                title={`Snapshot ${s.snapshot_id} · ${s.operation ?? 'unknown'} · ${formatTs(s.timestamp_ms)}${s.refs.length ? ` · ${s.refs.join(', ')}` : ''}`}
                aria-label={`Snapshot s${s.ordinal}, id ${s.snapshot_id}${s.is_current ? ', current' : ''}`}>
                s{s.ordinal}
                <Handle id={s.id} type="source" position={Position.Bottom} style={{ background: color, left: '50%' }} />
              </button>
            )
          })}
          {f.snapshots.length === 0 && <span className="text-muted-foreground">no snapshots</span>}
        </div>
      )}
    </div>
  )
}

function ListNode({ data }: NodeProps<Node<NodeData>>) {
  const l = data.placed.ref as DiagramManifestList
  const color = operationColor(l.operation)
  return (
    <div className={`w-[170px] rounded-md border-2 bg-card px-2 py-1.5 text-[11px] shadow-sm ${l.readable ? '' : 'border-dashed bg-destructive/10'} ${ring(data.focused)}`}
      style={{ borderColor: l.readable ? color : undefined, opacity: data.dim ? 0.35 : 1 }} role="button" aria-label={`Manifest list of snapshot ${l.snapshot_id}`}>
      {targetHandle}
      <div className="flex items-center justify-between"><span className="font-semibold">Manifest list</span>{tag('AVRO')}</div>
      <div className="truncate font-mono text-[10px] text-muted-foreground" title={l.path ?? ''}>{l.name}</div>
      <div>{l.readable ? `${formatNumber(l.manifests)} manifests` : <span className="text-destructive" title={l.error ?? ''}>unreadable</span>} · {l.operation ?? 'unknown'}</div>
      {sourceHandle}
    </div>
  )
}

function ManifestNode({ data }: NodeProps<Node<NodeData>>) {
  const m = data.placed.ref as DiagramManifest
  const del = m.content === 'deletes'
  return (
    <div className={`w-[170px] rounded-md border-2 bg-card px-2 py-1.5 text-[11px] shadow-sm ${del ? 'border-warning' : 'border-success'} ${m.readable ? '' : 'border-dashed'} ${ring(data.focused)}`}
      style={{ opacity: data.dim ? 0.35 : 1 }} role="button" aria-label={`${del ? 'Delete manifest' : 'Manifest'} ${m.name}, used by ${m.used_by.length} snapshots`}>
      {targetHandle}
      <div className="flex items-center justify-between"><span className="font-semibold">{del ? 'Delete manifest' : 'Manifest'}</span>{tag('AVRO')}</div>
      <div className="truncate font-mono text-[10px] text-muted-foreground" title={m.path}>{m.name}</div>
      <div>{formatNumber(m.live_files)} files · {formatBytes(m.size)}</div>
      {m.used_by.length > 1 && <div className="text-[10px] text-info">shared by {m.used_by.length} snapshots</div>}
      {sourceHandle}
    </div>
  )
}

function StackNode({ data }: NodeProps<Node<NodeData>>) {
  const s = data.placed.ref as DiagramStack
  const del = s.kind === 'delete'
  const border = del ? 'border-warning' : 'border-border'
  return (
    <div className="relative w-[170px]" style={{ opacity: data.dim ? 0.35 : 1 }} role="button" aria-label={`${s.files} ${del ? 'delete' : 'data'} files`}>
      {targetHandle}
      <div className={`absolute left-2 top-2 h-full w-full rounded-md border-2 bg-card ${border}`} aria-hidden />
      <div className={`absolute left-1 top-1 h-full w-full rounded-md border-2 bg-card ${border}`} aria-hidden />
      <div className={`relative rounded-md border-2 bg-card px-2 py-1.5 text-[11px] ${border} ${ring(data.focused)}`}>
        <div className="flex items-center justify-between"><span className="font-semibold">{del ? 'Delete files' : 'Data files'}</span>{tag((s.formats[0] ?? (del ? 'delete' : 'data')).toUpperCase())}</div>
        <div>{formatNumber(s.files)} files</div>
        <div className="text-muted-foreground">{formatNumber(s.rows)} rows{s.deleted_entries ? ` · ${formatNumber(s.deleted_entries)} deleted entries` : ''}</div>
      </div>
    </div>
  )
}

function BandNode({ data }: NodeProps<Node<NodeData>>) {
  return (
    <div className="h-full w-full rounded-lg border-2 border-dashed border-muted-foreground/40" style={{ pointerEvents: 'none' }} aria-hidden>
      <span className="m-2 inline-block text-xs font-semibold uppercase tracking-wide text-muted-foreground">{data.placed.label}</span>
    </div>
  )
}

const nodeTypes = { catalog: CatalogNode, metadata: MetadataNode, list: ListNode, manifest: ManifestNode, stack: StackNode, band: BandNode }

const EDGE_STYLE: Record<string, React.CSSProperties> = {
  catalog: { strokeWidth: 2.5 },
  'snapshot-list': {},
  'list-manifest': {},
  'manifest-files': { strokeDasharray: '4 3' },
}

export function FileLayoutDiagram({ graph, pickedSnapshot, focus, onFocus }: { graph: LayoutGraph; pickedSnapshot: string | null; focus: string | null; onFocus: (id: string | null) => void }) {
  const theme = useUiStore((s) => s.theme)
  const layout = React.useMemo(() => layoutDiagram(graph), [graph])
  const active = focus ?? (pickedSnapshot && graph.manifest_lists.some((l) => l.id === `ml:${pickedSnapshot}`) ? `ml:${pickedSnapshot}` : null)
  const hl = React.useMemo(() => highlightFrom(graph, active), [graph, active])

  const nodes: Node<NodeData>[] = React.useMemo(() => layout.nodes.map((p) => ({
    id: p.id, type: p.kind, position: { x: p.x, y: p.y }, width: p.width, height: p.height,
    draggable: false, selectable: p.kind !== 'band', focusable: p.kind !== 'band', zIndex: p.kind === 'band' ? -1 : 0,
    data: { placed: p, dim: !!hl && p.kind !== 'band' && !hl.nodes.has(p.id), focused: active === p.id, pickedSnapshot, onFocus },
  })), [layout, hl, active, pickedSnapshot, onFocus])

  const edges: Edge[] = React.useMemo(() => layout.edges.map((e) => {
    const on = !hl || hl.edges.has(e.id)
    return {
      id: e.id, source: e.source, target: e.target, sourceHandle: e.sourceHandle, type: 'default',
      markerEnd: { type: MarkerType.ArrowClosed }, animated: !!hl && on,
      style: { ...EDGE_STYLE[e.kind], opacity: on ? 1 : 0.12 },
    }
  }), [layout, hl])

  const t = graph.truncated
  return (
    <div className="space-y-2">
      {(t.snapshots || t.manifests || graph.errors.length > 0) && (
        <div role="status" className="flex items-start gap-2 rounded-md border border-warning/50 bg-warning/10 px-3 py-2 text-xs">
          <AlertTriangle className="mt-0.5 h-4 w-4 text-warning" aria-hidden />
          <div>
            {t.snapshots && <p>Showing the newest {graph.manifest_lists.length} of {t.total_snapshots} known snapshots.</p>}
            {t.manifests && <p>Some manifests are not drawn (diagram limit). Use the tree view for the full list.</p>}
            {graph.errors.map((e) => <p key={e}>{e}</p>)}
          </div>
        </div>
      )}
      <div className="relative h-[72vh] rounded-lg border bg-card" data-testid="file-layout-diagram">
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: 0.15 }} minZoom={0.15} nodesDraggable={false} nodesConnectable={false} colorMode={theme === 'light' ? 'light' : 'dark'}
          onNodeClick={(_, n) => { if (n.type !== 'band') onFocus(n.id) }} onPaneClick={() => onFocus(null)}>
          <Background />
          <Controls showInteractive={false} />
          <MiniMap pannable zoomable />
        </ReactFlow>
        <div className="pointer-events-none absolute right-3 top-3 rounded-md border bg-card/95 px-2 py-1.5 text-[11px] shadow-sm">
          <div className="font-semibold">Data file format</div>
          <div className="font-mono">{graph.formats.length ? graph.formats.map((f) => f.toUpperCase()).join(' | ') : 'unknown'}</div>
        </div>
      </div>
      <p className="text-xs text-muted-foreground">Click any box (or a snapshot circle) to follow its path; click the background to clear. Circles are snapshots (s0 = oldest known); a manifest with several arrows is shared by those snapshots.</p>
    </div>
  )
}
