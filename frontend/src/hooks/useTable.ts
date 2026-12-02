import { useQuery } from '@tanstack/react-query'
import { useParams } from 'react-router-dom'
import { connectionsApi, systemApi, tablesApi } from '@/api'
import type { Capabilities, TableInfo } from '@/api/types'
import { useUiStore } from '@/stores'

export const useTableRef = (): string => {
  const { tableRef } = useParams()
  if (!tableRef) throw new Error('useTableRef used outside /t/:tableRef')
  return tableRef
}

export const useCapabilities = () =>
  useQuery({ queryKey: ['capabilities'], queryFn: systemApi.capabilities, staleTime: 5 * 60_000 })

export const useTableOverview = (ref: string | null | undefined) =>
  useQuery({ queryKey: ['table', ref, 'overview'], queryFn: () => tablesApi.overview(ref!), enabled: !!ref })

/** The table the UI is currently focused on: the route's table, else the last opened one. */
export function useActiveTableRef(): string | null {
  const { tableRef } = useParams()
  const stored = useUiStore((s) => s.activeTableRef)
  return tableRef ?? stored
}

export function isFormatAvailable(caps: Capabilities | undefined, format: string): boolean {
  const f = caps?.formats.find((x) => x.format === format)
  return f ? f.status === 'supported' : true
}

export function tableSupports(table: TableInfo | undefined, features: string[] | undefined): boolean {
  if (!features || features.length === 0) return true
  if (!table) return true
  return features.some((f) => table.capabilities.supports.includes(f))
}

export const useConnections = () => useQuery({ queryKey: ['connections'], queryFn: () => connectionsApi.list().then((r) => r.items) })
export const useFavorites = () => useQuery({ queryKey: ['favorites'], queryFn: () => connectionsApi.favorites().then((r) => r.items) })
export const useRecents = () => useQuery({ queryKey: ['recents'], queryFn: () => connectionsApi.recents().then((r) => r.items) })

export function tableLabelFromRef(ref: string): string {
  const [, b64] = ref.split('~')
  if (!b64) return ref
  try {
    const s = atob(b64.replace(/-/g, '+').replace(/_/g, '/'))
    return s.length > 60 ? `…${s.slice(-57)}` : s
  } catch {
    return ref
  }
}
