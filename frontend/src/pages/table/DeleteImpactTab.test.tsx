import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { DeleteImpactTab } from './PlannerPage'

const data = vi.hoisted(() => ({ value: {} as object }))
vi.mock('@/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api')>()
  return { ...actual, plannersApi: { ...actual.plannersApi, deleteImpact: () => Promise.resolve(data.value) } }
})

function setup() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><DeleteImpactTab tableRef="1~abc" /></QueryClientProvider>)
}

describe('Delete impact', () => {
  it('renders the complete no-delete result', async () => {
    data.value = { snapshot_id: '1', total_data_files: 2, total_data_files_with_deletes: 0, ranked_files: [], delete_files: { total: 0, position: 0, equality: 0, deletion_vectors: 0 }, position_delete_files_scanned: 0, unattributed_position_delete_rows: 0, notes: ['No delete files in this snapshot.'] }
    setup()
    expect(await screen.findByText('No delete files in this snapshot.')).toBeInTheDocument()
    expect(screen.getByText('0 / 2')).toBeInTheDocument()
  })

  it('handles the old no-delete response from a running server', async () => {
    data.value = { snapshot_id: '1', total_data_files_with_deletes: 0, ranked_files: [], notes: ['No delete files in this snapshot.'] }
    setup()
    expect(await screen.findByText(/total data-file count is unavailable/)).toBeInTheDocument()
  })

  it('reports an incomplete response rather than claiming no deletes', async () => {
    data.value = { snapshot_id: '1', total_data_files_with_deletes: 1, ranked_files: [], notes: [] }
    setup()
    expect(await screen.findByText(/incomplete delete impact response/)).toBeInTheDocument()
  })
})
