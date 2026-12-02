export type NodeRef =
  | { type: 'table' | 'metadata' | 'metadata-json' | 'schemas' | 'partition-specs' | 'sort-orders' | 'snapshots' | 'snapshot-log' | 'metadata-log' | 'refs' | 'statistics' | 'properties' }
  | { type: 'schema' | 'spec' | 'sortorder' | 'snaplog' | 'metalog'; index: number }
  | { type: 'snapshot' | 'mlist'; snapshotId: string }
  | { type: 'manifest' | 'entries'; snapshotId: string; index: number }
  | { type: 'file' | 'ref' | 'stats' | 'prop'; value: string }
  | { type: 'unknown'; id: string }

const SIMPLE = new Set(['table', 'metadata', 'metadata-json', 'schemas', 'partition-specs', 'sort-orders', 'snapshots', 'snapshot-log', 'metadata-log', 'refs', 'statistics', 'properties'])

/** Tree node ids are `<kind>[:<args>]`; file ids carry the full storage path, which itself contains colons. */
export function parseNodeId(id: string): NodeRef {
  if (SIMPLE.has(id)) return { type: id } as NodeRef
  const i = id.indexOf(':')
  if (i < 0) return { type: 'unknown', id }
  const head = id.slice(0, i)
  const rest = id.slice(i + 1)
  switch (head) {
    case 'schema': case 'spec': case 'sortorder': case 'snaplog': case 'metalog': return { type: head, index: Number(rest) }
    case 'snapshot': case 'mlist': return { type: head, snapshotId: rest }
    case 'manifest': case 'entries': {
      const j = rest.lastIndexOf(':')
      return { type: head, snapshotId: rest.slice(0, j), index: Number(rest.slice(j + 1)) }
    }
    case 'file': case 'ref': case 'stats': case 'prop': return { type: head, value: rest }
    default: return { type: 'unknown', id }
  }
}

export const nodeTitle = (n: NodeRef): string => {
  switch (n.type) {
    case 'schema': return `Schema ${n.index}`
    case 'spec': return `Partition spec ${n.index}`
    case 'sortorder': return `Sort order ${n.index}`
    case 'snapshot': return `Snapshot ${n.snapshotId}`
    case 'mlist': return `Manifest list of snapshot ${n.snapshotId}`
    case 'manifest': return `Manifest #${n.index} (snapshot ${n.snapshotId})`
    case 'entries': return `Manifest entries #${n.index} (snapshot ${n.snapshotId})`
    case 'file': return n.value.split('/').pop() ?? n.value
    case 'ref': return `Ref ${n.value}`
    case 'stats': return `Statistics file (snapshot ${n.value})`
    case 'prop': return `Property ${n.value}`
    case 'unknown': return n.id
    default: return n.type.replace(/-/g, ' ')
  }
}

/** Directory chain from the table location down to the file's parent folder (ids used by the storage tree). */
export function ancestorDirectories(root: string, path: string): string[] {
  const base = root.replace(/\/+$/, '')
  if (!path.startsWith(`${base}/`)) return []
  const rel = path.slice(base.length + 1).split('/')
  rel.pop()
  const out = [base]
  let cur = base
  for (const seg of rel) {
    cur = `${cur}/${seg}`
    out.push(cur)
  }
  return out
}
