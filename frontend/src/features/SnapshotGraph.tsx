import * as React from 'react'
import { Handle, MarkerType, Position, ReactFlow, Background, Controls, MiniMap, type Edge, type Node, type NodeProps } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { AlertTriangle } from 'lucide-react'
import type { SnapshotGraph } from '@/api/types'
import { operationColor } from '@/components/common/badges'
import { formatTs } from '@/lib/utils'
import { useUiStore } from '@/stores'

interface SnapData extends Record<string, unknown> {
  id: string; operation: string | null; ts: number; refs: string[]; current: boolean; selected: boolean; missing?: boolean; seq: number | null
}

function SnapshotNode({ data }: NodeProps<Node<SnapData>>) {
  if (data.missing) {
    return (
      <div className="rounded-md border-2 border-dashed border-destructive bg-destructive/10 px-2 py-1.5 text-center text-[11px]" role="img" aria-label={`Missing parent snapshot ${data.id}`}>
        <Handle type="source" position={Position.Right} className="!bg-destructive" />
        <div className="flex items-center gap-1 font-semibold text-destructive"><AlertTriangle className="h-3 w-3" />missing parent</div>
        <div className="font-mono">{data.id}</div>
      </div>
    )
  }
  const color = operationColor(data.operation)
  return (
    <div className="w-[150px] rounded-md border-2 bg-card px-2 py-1.5 text-[11px] shadow-sm" style={{ borderColor: color, boxShadow: data.selected ? `0 0 0 3px ${color}55` : undefined }} role="button" aria-label={`Snapshot ${data.id}, ${data.operation ?? 'unknown'}${data.current ? ', current' : ''}`}>
      <Handle type="target" position={Position.Left} style={{ background: color }} />
      <div className="flex items-center justify-between gap-1">
        <span className="truncate font-mono font-semibold">{data.id}</span>
        {data.current && <span title="Current snapshot" className="rounded-full bg-success px-1.5 text-[9px] font-bold text-success-foreground">CURRENT</span>}
      </div>
      <div className="flex items-center gap-1"><span className="inline-block h-2 w-2 rounded-full" style={{ background: color }} aria-hidden />{data.operation ?? 'unknown'}{data.seq != null && <span className="text-muted-foreground"> · #{data.seq}</span>}</div>
      <div className="text-muted-foreground">{formatTs(data.ts).slice(0, 16)}</div>
      {data.refs.length > 0 && <div className="mt-0.5 flex flex-wrap gap-0.5">{data.refs.map((r) => <span key={r} className="rounded bg-primary/15 px-1 text-[9px] text-primary">{r}</span>)}</div>}
      <Handle type="source" position={Position.Right} style={{ background: color }} />
    </div>
  )
}

const nodeTypes = { snapshot: SnapshotNode }

/** Chronological columns; each branch of the parent graph gets its own lane. */
export function layoutGraph(g: SnapshotGraph, selected: string | null): { nodes: Node<SnapData>[]; edges: Edge[] } {
  const byTime = [...g.nodes].sort((a, b) => a.timestamp_ms - b.timestamp_ms || (a.sequence_number ?? 0) - (b.sequence_number ?? 0))
  const parentOf = new Map<string, string>()
  g.edges.forEach((e) => parentOf.set(e.to, e.from))
  const lane = new Map<string, number>()
  const childCount = new Map<string, number>()
  let nextLane = 0
  for (const n of byTime) {
    const p = parentOf.get(n.id)
    if (p !== undefined && lane.has(p) && !childCount.get(p)) lane.set(n.id, lane.get(p)!)
    else lane.set(n.id, nextLane++)
    if (p !== undefined) childCount.set(p, (childCount.get(p) ?? 0) + 1)
  }
  const nodes: Node<SnapData>[] = byTime.map((n, i) => ({
    id: n.id, type: 'snapshot', position: { x: i * 190, y: (lane.get(n.id) ?? 0) * 110 },
    data: { id: n.id, operation: n.operation, ts: n.timestamp_ms, refs: n.refs, current: n.is_current, selected: n.id === selected, seq: n.sequence_number },
  }))
  const edges: Edge[] = g.edges.map((e) => ({
    id: `${e.from}->${e.to}`, source: e.from, target: e.to, type: 'smoothstep', markerEnd: { type: MarkerType.ArrowClosed },
    animated: g.nodes.find((n) => n.id === e.to)?.is_current ?? false,
  }))
  g.dangling_parents.forEach((d, i) => {
    const target = nodes.find((n) => n.id === d.snapshot)
    const mid = `missing:${d.missing_parent}`
    if (!nodes.some((n) => n.id === mid)) nodes.push({ id: mid, type: 'snapshot', position: { x: (target?.position.x ?? 0) - 170, y: (target?.position.y ?? 0) - 70 - i * 10 }, data: { id: d.missing_parent, operation: null, ts: 0, refs: [], current: false, selected: false, missing: true, seq: null } })
    edges.push({ id: `${mid}->${d.snapshot}`, source: mid, target: d.snapshot, type: 'smoothstep', style: { stroke: 'hsl(var(--destructive))', strokeDasharray: '5 4' }, markerEnd: { type: MarkerType.ArrowClosed } })
  })
  return { nodes, edges }
}

export function SnapshotGraphView({ graph, selected, onSelect }: { graph: SnapshotGraph; selected: string | null; onSelect: (id: string) => void }) {
  const theme = useUiStore((s) => s.theme)
  const { nodes, edges } = React.useMemo(() => layoutGraph(graph, selected), [graph, selected])
  return (
    <div className="space-y-2">
      {graph.dangling_parents.length > 0 && (
        <div role="alert" className="flex items-start gap-2 rounded-md border border-destructive/50 bg-destructive/10 px-3 py-2 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 text-destructive" aria-hidden />
          <div><p className="font-medium">Dangling parent references</p><ul className="text-xs">{graph.dangling_parents.map((d) => <li key={d.snapshot}>Snapshot <span className="font-mono">{d.snapshot}</span> points to missing parent <span className="font-mono">{d.missing_parent}</span> (expired or lost).</li>)}</ul></div>
        </div>
      )}
      <div className="h-[420px] rounded-lg border bg-card" data-testid="snapshot-graph">
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: 0.2 }} minZoom={0.2} nodesDraggable={false} nodesConnectable={false} colorMode={theme === 'light' ? 'light' : 'dark'}
          onNodeClick={(_, n) => { if (!n.id.startsWith('missing:')) onSelect(n.id) }}>
          <Background />
          <Controls showInteractive={false} />
          <MiniMap pannable zoomable nodeColor={(n) => operationColor((n.data as SnapData).operation)} />
        </ReactFlow>
      </div>
      <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground" aria-label="Legend">
        {(['append', 'overwrite', 'delete', 'replace'] as const).map((op) => <span key={op} className="inline-flex items-center gap-1"><span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: operationColor(op) }} />{op}</span>)}
        <span className="inline-flex items-center gap-1"><span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: operationColor(null) }} />other</span>
      </div>
      <details className="text-xs"><summary className="cursor-pointer text-muted-foreground">Text alternative ({graph.nodes.length} snapshots, {graph.edges.length} parent links)</summary>
        <ul className="mt-1 list-disc pl-5">{graph.edges.map((e) => <li key={`${e.from}-${e.to}`}>{e.from} → {e.to}</li>)}</ul>
      </details>
    </div>
  )
}
