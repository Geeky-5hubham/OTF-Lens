import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { NodeDetails } from '@/features/metadata/NodeDetails'
import FileTreePage from './FileTreePage'

const api = vi.hoisted(() => ({ diagram: vi.fn(), raw: vi.fn(), versions: vi.fn() }))
vi.mock('@/api', async (original) => {
  const actual = await original<typeof import('@/api')>()
  return { ...actual, fileTreeApi: { ...actual.fileTreeApi, diagram: api.diagram }, tablesApi: { ...actual.tablesApi, raw: api.raw, metadataVersions: api.versions } }
})
vi.mock('@/hooks/useTable', () => ({
  useTableRef: () => 'table-ref',
  useTableOverview: () => ({ data: { table: { metadata_location: 'v3.json', loaded_at_ms: 1 } } }),
}))
vi.mock('@/features/fileDiagram/FileLayoutDiagram', () => ({
  FileLayoutDiagram: ({ onFocus }: { onFocus: (id: string) => void }) => (
    <div><button onClick={() => onFocus('mdf:0')}>Current file</button><button onClick={() => onFocus('mdf:1')}>Previous file</button><button onClick={() => onFocus('mdf:2')}>Unavailable file</button></div>
  ),
}))
vi.mock('@/components/json/JsonViewer', () => ({
  JsonViewer: ({ value }: { value: unknown }) => <pre>{JSON.stringify(value)}</pre>,
}))

function renderWithProviders(element: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><MemoryRouter>{element}</MemoryRouter></QueryClientProvider>)
}

beforeEach(() => {
  vi.clearAllMocks()
  api.diagram.mockResolvedValue({
    catalog: { metadata_location: 'v3.json' },
    metadata_files: [
      { id: 'mdf:0', path: 'v3.json', name: 'v3.json', raw: 'metadata-json', current: true, snapshot_count: 3 },
      { id: 'mdf:1', path: 'v2.json', name: 'v2.json', raw: 'metalog:4', current: false, snapshot_count: 2 },
      { id: 'mdf:2', path: 'v1.json', name: 'v1.json', raw: 'metalog:3', current: false, snapshot_count: 0, missing: true },
    ],
    manifest_lists: [], manifests: [], data_stacks: [], edges: [],
  })
  api.raw.mockImplementation((_ref: string, node: string) => Promise.resolve(
    node === 'metalog:3'
      ? { kind: 'metadata-log entry (file not readable)', source: 'v1.json', content: { read_error: 'file missing' } }
      : { kind: 'metadata.json', source: node, content: { selected: node } },
  ))
  api.versions.mockResolvedValue({ items: [
    { metadata_file: 'v1.json', timestamp_ms: 1, current: false },
    { metadata_file: 'v2.json', timestamp_ms: 2, current: false },
    { metadata_file: 'v3.json', timestamp_ms: 3, current: true },
  ] })
})

describe('metadata file content', () => {
  it('loads the selected historical, current and unavailable files in the diagram', async () => {
    renderWithProviders(<FileTreePage view="diagram" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Previous file' }))
    fireEvent.click(screen.getByRole('button', { name: 'Show decoded content' }))
    expect(await screen.findByText('{"selected":"metalog:4"}')).toBeInTheDocument()
    expect(api.raw).toHaveBeenCalledWith('table-ref', 'metalog:4')
    fireEvent.click(screen.getByRole('button', { name: 'Current file' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Show decoded content' }))
    expect(await screen.findByText('{"selected":"metadata-json"}')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Unavailable file' }))
    expect(screen.getByText('File missing or unreadable in storage')).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Show decoded content' }))
    expect(await screen.findByText('{"read_error":"file missing"}')).toBeInTheDocument()
  })

  it('selects the correct metadata-log entry from the versions list', async () => {
    const select = vi.fn()
    renderWithProviders(<NodeDetails tableRef="table-ref" nodeId="metadata-json" onSelectNode={select} />)
    fireEvent.click(await screen.findByRole('button', { name: 'v2.json' }))
    expect(select).toHaveBeenCalledWith('metalog:1')
    fireEvent.click(screen.getByRole('button', { name: 'v3.json' }))
    await waitFor(() => expect(select).toHaveBeenCalledWith('metadata-json'))
  })
})
