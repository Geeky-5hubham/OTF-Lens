import * as React from 'react'

export interface ChildState<N> {
  nodes: N[]
  hasMore: boolean
  status: 'loading' | 'ready' | 'error'
  error?: string
  nextOffset: number
}

export type TreeRow<N> =
  | { kind: 'node'; key: string; id: string; node: N; level: number; parentId: string | null; expandable: boolean; expanded: boolean; posInSet: number; setSize: number }
  | { kind: 'more'; key: string; parentId: string | null; level: number; loading: boolean }
  | { kind: 'loading'; key: string; level: number }
  | { kind: 'error'; key: string; level: number; message: string; parentId: string | null }

const ROOT = '__root__'

export interface LazyTreeOptions<N> {
  getId: (n: N) => string
  hasChildren: (n: N) => boolean
  /** parentId === null requests the root level. */
  fetchChildren: (parentId: string | null, offset: number) => Promise<{ nodes: N[]; hasMore: boolean }>
  initialExpanded?: string[]
  /** Change to discard everything that was loaded (e.g. after a table refresh). */
  resetKey?: unknown
}

/** Lazy, paginated tree state: children are fetched only when a node is expanded. */
export function useLazyTree<N>(opts: LazyTreeOptions<N>) {
  const { getId, hasChildren, fetchChildren, initialExpanded, resetKey } = opts
  const [children, setChildren] = React.useState<Record<string, ChildState<N>>>({})
  const [expanded, setExpanded] = React.useState<Set<string>>(() => new Set(initialExpanded ?? []))
  const inflight = React.useRef(new Set<string>())
  const fetchRef = React.useRef(fetchChildren)
  fetchRef.current = fetchChildren

  const firstReset = React.useRef(true)
  React.useEffect(() => {
    if (firstReset.current) {
      firstReset.current = false
      return
    }
    inflight.current = new Set()
    setChildren({})
    setExpanded(new Set(initialExpanded ?? []))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resetKey])

  const load = React.useCallback((parentId: string | null, append = false) => {
    const key = parentId ?? ROOT
    const guard = `${key}:${append ? 'more' : 'first'}`
    if (inflight.current.has(guard)) return
    inflight.current.add(guard)
    setChildren((c) => ({
      ...c,
      [key]: { nodes: append ? (c[key]?.nodes ?? []) : [], hasMore: false, nextOffset: c[key]?.nextOffset ?? 0, status: 'loading' },
    }))
    const offset = append ? (children[key]?.nextOffset ?? 0) : 0
    fetchRef.current(parentId, offset).then(
      (res) => {
        inflight.current.delete(guard)
        setChildren((c) => {
          const prev = append ? (c[key]?.nodes ?? []) : []
          return { ...c, [key]: { nodes: [...prev, ...res.nodes], hasMore: res.hasMore, status: 'ready', nextOffset: offset + res.nodes.length } }
        })
      },
      (e: unknown) => {
        inflight.current.delete(guard)
        setChildren((c) => ({ ...c, [key]: { nodes: c[key]?.nodes ?? [], hasMore: false, nextOffset: offset, status: 'error', error: e instanceof Error ? e.message : 'Failed to load' } }))
      },
    )
  }, [children])

  // Load the root and any expanded node whose children have not been requested yet.
  React.useEffect(() => {
    if (!children[ROOT]) load(null)
    for (const id of expanded) if (!children[id]) load(id)
  }, [children, expanded, load, resetKey])

  const toggle = React.useCallback((id: string) => {
    setExpanded((s) => {
      const n = new Set(s)
      if (n.has(id)) n.delete(id)
      else n.add(id)
      return n
    })
  }, [])
  const expand = React.useCallback((id: string) => setExpanded((s) => (s.has(id) ? s : new Set(s).add(id))), [])
  const collapse = React.useCallback((id: string) => setExpanded((s) => { if (!s.has(id)) return s; const n = new Set(s); n.delete(id); return n }), [])
  const loadMore = React.useCallback((parentId: string | null) => load(parentId, true), [load])
  const retry = React.useCallback((parentId: string | null) => load(parentId, false), [load])

  const rows = React.useMemo(() => {
    const out: TreeRow<N>[] = []
    const walk = (parentId: string | null, level: number) => {
      const st = children[parentId ?? ROOT]
      if (!st) {
        out.push({ kind: 'loading', key: `loading:${parentId ?? ROOT}`, level })
        return
      }
      st.nodes.forEach((node, i) => {
        const id = getId(node)
        const expandable = hasChildren(node)
        const isOpen = expandable && expanded.has(id)
        out.push({ kind: 'node', key: id, id, node, level, parentId, expandable, expanded: isOpen, posInSet: i + 1, setSize: st.nodes.length + (st.hasMore ? 1 : 0) })
        if (isOpen) walk(id, level + 1)
      })
      if (st.status === 'loading' && st.nodes.length === 0) out.push({ kind: 'loading', key: `loading:${parentId ?? ROOT}`, level })
      if (st.status === 'error') out.push({ kind: 'error', key: `error:${parentId ?? ROOT}`, level, message: st.error ?? 'Failed to load', parentId })
      if (st.hasMore || (st.status === 'loading' && st.nodes.length > 0)) out.push({ kind: 'more', key: `more:${parentId ?? ROOT}`, parentId, level, loading: st.status === 'loading' })
    }
    walk(null, 1)
    return out
  }, [children, expanded, getId, hasChildren])

  return { rows, expanded, toggle, expand, collapse, loadMore, retry, children }
}
