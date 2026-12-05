import { describe, expect, it } from 'vitest'
import type { DiagramManifest, LayoutGraph } from '@/api/assistant'
import { highlightFrom, layoutDiagram, nodeOf } from './layout'

const manifest = (n: number, used_by: string[]): DiagramManifest => ({
  id: `mf:${n}`, path: `s3://b/m${n}.avro`, name: `m${n}.avro`, content: 'data', spec_id: 0, size: 10, added_files: 1, existing_files: 0, deleted_files: 0,
  live_files: 1, live_rows: 5, sequence_number: 1, used_by, formats: ['parquet'], readable: true, raw: null,
})

// two snapshots; m0 is shared by both (the crossing arrows of the classic picture)
const graph: LayoutGraph = {
  catalog: { id: 'catalog', label: 'Catalog pointer', metadata_location: 's3://b/v2.json' },
  metadata_files: [
    { id: 'mdf:0', path: 's3://b/v2.json', raw: 'metadata-json', name: 'v2.json', version: 2, current: true, missing: false, timestamp_ms: 2, snapshot_count: 2,
      snapshots: [{ id: 'snap:0:1', snapshot_id: '1', ordinal: 0, operation: 'append', timestamp_ms: 1, is_current: false, refs: [] }, { id: 'snap:0:2', snapshot_id: '2', ordinal: 1, operation: 'append', timestamp_ms: 2, is_current: true, refs: ['main'] }] },
    { id: 'mdf:1', path: 's3://b/v1.json', raw: 'metalog:0', name: 'v1.json', version: 1, current: false, missing: false, timestamp_ms: 1, snapshot_count: 1,
      snapshots: [{ id: 'snap:1:1', snapshot_id: '1', ordinal: 0, operation: 'append', timestamp_ms: 1, is_current: false, refs: [] }] },
  ],
  manifest_lists: [
    { id: 'ml:2', snapshot_id: '2', path: 's3://b/l2.avro', name: 'l2.avro', operation: 'append', timestamp_ms: 2, manifests: 2, readable: true, error: null },
    { id: 'ml:1', snapshot_id: '1', path: 's3://b/l1.avro', name: 'l1.avro', operation: 'append', timestamp_ms: 1, manifests: 1, readable: true, error: null },
  ],
  manifests: [manifest(1, ['2']), manifest(0, ['1', '2'])],
  data_stacks: [
    { id: 'ds:mf:0', manifest_id: 'mf:0', kind: 'data', files: 1, rows: 5, deleted_entries: 0, formats: ['parquet'], readable: true },
    { id: 'ds:mf:1', manifest_id: 'mf:1', kind: 'data', files: 1, rows: 5, deleted_entries: 0, formats: ['parquet'], readable: true },
  ],
  edges: [
    { from: 'catalog', to: 'mdf:0', kind: 'catalog' },
    { from: 'ml:1', to: 'mf:0', kind: 'list-manifest' }, { from: 'ml:2', to: 'mf:1', kind: 'list-manifest' }, { from: 'ml:2', to: 'mf:0', kind: 'list-manifest' },
    { from: 'mf:0', to: 'ds:mf:0', kind: 'manifest-files' }, { from: 'mf:1', to: 'ds:mf:1', kind: 'manifest-files' },
    { from: 'snap:0:1', to: 'ml:1', kind: 'snapshot-list' }, { from: 'snap:0:2', to: 'ml:2', kind: 'snapshot-list' }, { from: 'snap:1:1', to: 'ml:1', kind: 'snapshot-list' },
  ],
  formats: ['parquet'], truncated: { snapshots: false, manifests: false, total_snapshots: 2 }, errors: [], format_version: 2,
}

describe('layoutDiagram', () => {
  const layout = layoutDiagram(graph)
  const at = (id: string) => layout.nodes.find((n) => n.id === id)!

  it('stacks the layers top to bottom', () => {
    expect(at('catalog').y).toBeLessThan(at('mdf:0').y)
    expect(at('mdf:0').y).toBeLessThan(at('ml:1').y)
    expect(at('ml:1').y).toBeLessThan(at('mf:0').y)
    expect(at('mf:0').y).toBeLessThan(at('ds:mf:0').y)
  })

  it('puts the older metadata file left of the current one and the catalog above the current one', () => {
    expect(at('mdf:1').x).toBeLessThan(at('mdf:0').x)
    expect(at('mdf:1').x + at('mdf:1').width).toBeLessThanOrEqual(at('mdf:0').x)
    const c = at('catalog'); const cur = at('mdf:0')
    expect(c.x + c.width / 2).toBeCloseTo(cur.x + cur.width / 2)
  })

  it('places the shared manifest between the lists that use it and keeps stacks under their manifest', () => {
    expect(at('ds:mf:0').x).toBe(at('mf:0').x)
    expect(at('mf:0').x).toBeLessThan(at('mf:1').x)
    const xs = layout.nodes.filter((n) => n.kind === 'manifest').map((n) => n.x)
    expect(new Set(xs).size).toBe(xs.length)
  })

  it('draws both layer bands and routes circle edges from their handle', () => {
    expect(layout.nodes.filter((n) => n.kind === 'band').map((n) => n.label)).toEqual(['metadata layer', 'data layer'])
    const e = layout.edges.find((x) => x.id === 'snap:0:2->ml:2')!
    expect(e.source).toBe('mdf:0')
    expect(e.sourceHandle).toBe('snap:0:2')
  })
})

describe('highlightFrom', () => {
  it('follows a snapshot list down to its data files and up to the metadata files and catalog', () => {
    const h = highlightFrom(graph, 'ml:1')!
    expect([...h.nodes].sort()).toEqual(['catalog', 'ds:mf:0', 'mdf:0', 'mdf:1', 'mf:0', 'ml:1'])
    expect(h.nodes.has('mf:1')).toBe(false)
    expect(h.edges.has('ml:2->mf:0')).toBe(false)
  })

  it('does not leak into sibling snapshots when walking up from a shared manifest', () => {
    const h = highlightFrom(graph, 'mf:1')!
    expect(h.nodes.has('ml:2')).toBe(true)
    expect(h.nodes.has('ml:1')).toBe(false)
  })

  it('returns null with no focus and maps circles to their metadata file', () => {
    expect(highlightFrom(graph, null)).toBeNull()
    expect(nodeOf('snap:3:99')).toBe('mdf:3')
  })
})
