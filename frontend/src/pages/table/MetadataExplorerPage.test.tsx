import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MetadataExplorerPage from './MetadataExplorerPage'
import { LegacyFileTreeRedirect } from '@/App'

const state = vi.hoisted(() => ({ supports: ['metadata_tree', 'files'] }))

vi.mock('@/hooks/useTable', () => ({
  useTableRef: () => '1~abc',
  useTableOverview: () => ({ data: { table: { capabilities: { supports: state.supports } } } }),
  tableSupports: (_table: unknown, features: string[]) => features.some((feature) => state.supports.includes(feature)),
}))
vi.mock('./FileTreePage', () => ({ default: ({ view }: { view: string }) => <div>{view} content</div> }))
vi.mock('@/features/metadata/NodeDetails', () => ({ NodeDetails: () => <div>Structure content</div> }))
vi.mock('@/features/metadata/RawInspector', () => ({ RawInspector: () => <div>Raw content</div> }))
vi.mock('@/components/tree/VirtualTree', () => ({ VirtualTree: () => <div>Logical tree</div> }))
vi.mock('@/components/tree/useLazyTree', () => ({ useLazyTree: () => ({ rows: [] }) }))

function Location() {
  const { pathname, search, hash } = useLocation()
  return <div data-testid="location">{pathname}{search}{hash}</div>
}

function setup(path = '/t/1~abc/metadata?node=table&mode=storage') {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/t/:tableRef/metadata" element={<><MetadataExplorerPage /><Location /></>} />
        <Route path="/t/:tableRef/file-tree" element={<LegacyFileTreeRedirect />} />
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => { state.supports = ['metadata_tree', 'files'] })

describe('Metadata Explorer views', () => {
  it('switches between views while preserving existing metadata link parameters', async () => {
    setup('/t/1~abc/metadata?node=manifest%3A1&mode=logical')
    expect(screen.getByRole('tab', { name: 'Table structure' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByText('Structure content')).toBeInTheDocument()
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'File lineage' }), { button: 0 })
    expect(screen.getByText('lineage content')).toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('node=manifest%3A1&mode=logical&view=lineage')
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Diagram' }), { button: 0 })
    expect(screen.getByText('diagram content')).toBeInTheDocument()
    fireEvent.keyDown(screen.getByRole('tab', { name: 'Table structure' }), { key: 'Enter' })
    expect(screen.getByText('Structure content')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('mode=logical'))
  })

  it('opens shared diagram links directly', () => {
    setup('/t/1~abc/metadata?view=diagram')
    expect(screen.getByRole('tab', { name: 'Diagram' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByText('diagram content')).toBeInTheDocument()
  })

  it('gates unsupported views and selects an available default', () => {
    state.supports = ['files']
    setup('/t/1~abc/metadata')
    expect(screen.getByRole('tab', { name: 'Table structure' })).toBeDisabled()
    expect(screen.getByText('lineage content')).toBeInTheDocument()
  })

  it('explains an unsupported deep-linked view', () => {
    state.supports = ['metadata_tree']
    setup('/t/1~abc/metadata?view=diagram')
    expect(screen.getByRole('status')).toHaveTextContent('not supported')
    expect(screen.getByRole('tab', { name: 'Diagram' })).toBeDisabled()
  })

  it('redirects old File Tree links to the diagram without discarding parameters', () => {
    setup('/t/1~abc/file-tree?foo=bar#section')
    expect(screen.getByText('diagram content')).toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('/t/1~abc/metadata?foo=bar&view=diagram#section')
  })
})
