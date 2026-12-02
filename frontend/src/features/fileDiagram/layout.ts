import type { DiagramEdge, DiagramManifest, DiagramManifestList, DiagramMetadataFile, DiagramStack, LayoutGraph } from '@/api/assistant'

export const COL = 200
export const NODE_W = 170
const CIRCLE_W = 46
const Y = { catalog: 0, metadata: 110, lists: 310, manifests: 440, stacks: 600 }
const BAND_PAD = 30

export type DiagramNodeKind = 'catalog' | 'metadata' | 'list' | 'manifest' | 'stack' | 'band'

export interface PlacedNode {
  id: string
  kind: DiagramNodeKind
  x: number
  y: number
  width: number
  height: number
  ref?: DiagramMetadataFile | DiagramManifestList | DiagramManifest | DiagramStack
  label?: string
}

export interface Highlight { nodes: Set<string>; edges: Set<string> }

export interface DiagramLayout {
  nodes: PlacedNode[]
  edges: (DiagramEdge & { id: string; source: string; target: string; sourceHandle?: string })[]
}

/** Edges leave a snapshot circle (`snap:<file>:<id>`) that lives inside its metadata-file node. */
export const nodeOf = (id: string): string => (id.startsWith('snap:') ? `mdf:${id.split(':')[1]}` : id)

const mean = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : 0)

export function metadataWidth(f: DiagramMetadataFile): number {
  return Math.max(170, 28 + f.snapshots.length * CIRCLE_W)
}

/**
 * Layers top to bottom like the Iceberg architecture picture: catalog pointer, metadata files (oldest left, current right) holding snapshot circles,
 * manifest lists, manifests, data-file stacks. Manifests are ordered by the average position of the lists that use them so shared manifests sit
 * between their parents and arrows cross as little as the data allows.
 */
export function layoutDiagram(g: LayoutGraph): DiagramLayout {
  const lists = [...g.manifest_lists].sort((a, b) => a.timestamp_ms - b.timestamp_ms)
  const listIndex = new Map(lists.map((l, i) => [l.snapshot_id, i]))

  const manifests = [...g.manifests].sort((a, b) => {
    const pa = mean(a.used_by.map((s) => listIndex.get(s) ?? 0))
    const pb = mean(b.used_by.map((s) => listIndex.get(s) ?? 0))
    return pa - pb || a.id.localeCompare(b.id, undefined, { numeric: true })
  })
  const mx = new Map(manifests.map((m, i) => [m.id, i * COL]))

  const listX = new Map<string, number>()
  let prev = -COL
  lists.forEach((l) => {
    const kids = g.edges.filter((e) => e.kind === 'list-manifest' && e.from === l.id).map((e) => mx.get(e.to)).filter((v): v is number => v !== undefined)
    const x = Math.max(kids.length ? mean(kids) : prev + COL, prev + COL)
    listX.set(l.id, x)
    prev = x
  })

  const nodes: PlacedNode[] = []
  lists.forEach((l) => nodes.push({ id: l.id, kind: 'list', x: listX.get(l.id)!, y: Y.lists, width: NODE_W, height: 84, ref: l }))
  manifests.forEach((m) => nodes.push({ id: m.id, kind: 'manifest', x: mx.get(m.id)!, y: Y.manifests, width: NODE_W, height: 90, ref: m }))
  g.data_stacks.forEach((s) => nodes.push({ id: s.id, kind: 'stack', x: mx.get(s.manifest_id) ?? 0, y: Y.stacks, width: NODE_W, height: 88, ref: s }))

  // metadata files oldest -> newest; centred over the lists of their snapshots but never overlapping
  const files = [...g.metadata_files].reverse()
  let cursor = -Infinity
  const mdPlaced: PlacedNode[] = files.map((f) => {
    const w = metadataWidth(f)
    const centres = f.snapshots.map((s) => listX.get(`ml:${s.snapshot_id}`)).filter((v): v is number => v !== undefined).map((x) => x + NODE_W / 2)
    const desired = (centres.length ? mean(centres) : cursor === -Infinity ? 0 : cursor + w / 2) - w / 2
    const x = cursor === -Infinity ? desired : Math.max(desired, cursor + 40)
    cursor = x + w
    return { id: f.id, kind: 'metadata' as const, x, y: Y.metadata, width: w, height: 110, ref: f }
  })
  nodes.push(...mdPlaced)

  const current = mdPlaced.find((n) => (n.ref as DiagramMetadataFile).current) ?? mdPlaced[mdPlaced.length - 1]
  if (current) nodes.push({ id: 'catalog', kind: 'catalog', x: current.x + current.width / 2 - NODE_W / 2, y: Y.catalog, width: NODE_W, height: 56, label: g.catalog.label })

  const body = nodes.filter((n) => n.kind !== 'catalog')
  if (body.length) {
    const minX = Math.min(...body.map((n) => n.x)) - BAND_PAD
    const maxX = Math.max(...body.map((n) => n.x + n.width)) + BAND_PAD
    const bottomMeta = Y.manifests + 90 + 24
    nodes.unshift(
      { id: 'band:metadata', kind: 'band', x: minX, y: Y.metadata - 34, width: maxX - minX, height: bottomMeta - (Y.metadata - 34), label: 'metadata layer' },
      { id: 'band:data', kind: 'band', x: minX, y: Y.stacks - 34, width: maxX - minX, height: 88 + 34 + 24, label: 'data layer' },
    )
  }

  const edges = g.edges.map((e) => ({ ...e, id: `${e.from}->${e.to}`, source: nodeOf(e.from), target: e.to, sourceHandle: e.from.startsWith('snap:') ? e.from : undefined }))
  return { nodes, edges }
}

/** Everything reachable downstream (children) and upstream (parents) of `start`, following edges only in one direction each. */
export function highlightFrom(g: Pick<LayoutGraph, 'edges'>, start: string | null): Highlight | null {
  if (!start) return null
  const nodes = new Set<string>([start])
  const edges = new Set<string>()
  const walk = (dir: 'down' | 'up') => {
    const queue = [start]
    const seen = new Set(queue)
    while (queue.length) {
      const cur = queue.shift()!
      for (const e of g.edges) {
        const from = nodeOf(e.from)
        const [here, next] = dir === 'down' ? [from, e.to] : [e.to, from]
        if (here !== cur) continue
        edges.add(`${e.from}->${e.to}`)
        nodes.add(next)
        if (!seen.has(next)) { seen.add(next); queue.push(next) }
      }
    }
  }
  walk('down')
  walk('up')
  return { nodes, edges }
}
