import { describe, expect, it } from 'vitest'
import type { Capabilities, TableInfo, User } from '@/api/types'
import { NAV_ITEMS, navState } from './nav'

const user = (role: string, permissions: string[]) => ({ id: 1, username: 'u', role, permissions }) as unknown as User
const viewer = user('viewer', ['tables:read', 'connections:read', 'investigations:read'])
const admin = user('admin', ['*'])
const item = (id: string) => NAV_ITEMS.find((i) => i.id === id)!
const table = (supports: string[], format = 'iceberg') => ({ format, capabilities: { supports } }) as unknown as TableInfo
const caps = { formats: [{ format: 'iceberg', status: 'supported' }, { format: 'delta', status: 'supported' }, { format: 'hudi', status: 'contract-only' }] } as unknown as Capabilities

describe('sidebar gating', () => {
  it('hides what the role cannot use', () => {
    expect(navState(item('admin'), { user: viewer, tableRef: null }).visible).toBe(false)
    expect(navState(item('planner'), { user: viewer, tableRef: 'r' }).visible).toBe(false)
    expect(navState(item('admin'), { user: admin, tableRef: null }).visible).toBe(true)
  })

  it('disables table sections until a table is open', () => {
    const s = navState(item('files'), { user: viewer, tableRef: null })
    expect(s).toMatchObject({ visible: true, disabled: true, href: '/catalog' })
  })

  it('shows only supported functionality for the open table', () => {
    const supported = table(['files', 'metadata_tree'])
    expect(navState(item('files'), { user: viewer, tableRef: 'r', table: supported, capabilities: caps }).disabled).toBe(false)
    expect(navState(item('teradata'), { user: viewer, tableRef: 'r', table: supported, capabilities: caps })).toMatchObject({ disabled: true })
  })

  it('exposes file views through Metadata Explorer instead of a separate sidebar entry', () => {
    expect(NAV_ITEMS.find((i) => i.id === 'file-tree')).toBeUndefined()
    expect(navState(item('metadata'), { user: viewer, tableRef: 'r', table: table(['files']), capabilities: caps }).disabled).toBe(false)
  })

  it('disables everything for contract-only formats', () => {
    const s = navState(item('files'), { user: viewer, tableRef: 'r', table: table(['files'], 'hudi'), capabilities: caps })
    expect(s.disabled).toBe(true)
    expect(s.reason).toMatch(/contract-only/)
  })

  it('offers the Delta Explorer only for Delta tables and keeps Iceberg-only sections away from them', () => {
    const delta = table(['delta_explorer', 'diagnostics'], 'delta')
    const iceberg = table(['files', 'metadata_tree'])
    expect(navState(item('delta'), { user: viewer, tableRef: 'r', table: delta, capabilities: caps })).toMatchObject({ visible: true, disabled: false })
    expect(navState(item('delta'), { user: viewer, tableRef: 'r', table: iceberg, capabilities: caps })).toMatchObject({ visible: false, disabled: true })
    expect(navState(item('diagnostics'), { user: viewer, tableRef: 'r', table: delta, capabilities: caps }).disabled).toBe(false)
    expect(navState(item('metadata'), { user: viewer, tableRef: 'r', table: delta, capabilities: caps })).toMatchObject({ disabled: true, reason: expect.stringMatching(/not supported for this delta table/i) })
    expect(navState(item('planner'), { user: admin, tableRef: 'r', table: delta, capabilities: caps }).disabled).toBe(true)
    const reports = navState(item('reports'), { user: admin, tableRef: 'r', table: delta, capabilities: caps })
    expect(reports.visible).toBe(false)
    expect(navState(item('reports'), { user: admin, tableRef: 'r', table: iceberg, capabilities: caps }).visible).toBe(true)
  })

  it('shows the Delta Explorer entry as unavailable until a table is open', () => {
    expect(navState(item('delta'), { user: viewer, tableRef: null })).toMatchObject({ visible: true, disabled: true, href: '/catalog' })
  })
})
