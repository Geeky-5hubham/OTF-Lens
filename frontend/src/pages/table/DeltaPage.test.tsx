import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { DeltaSummary, DeltaVersion } from '@/api'
import { TooltipProvider } from '@/components/ui/tabs'
import { useSelectionStore } from '@/stores'
import DeltaPage from './DeltaPage'

const api = vi.hoisted(() => ({
  summary: vi.fn(), versions: vi.fn(), version: vi.fn(), schema: vi.fn(), files: vi.fn(), groups: vi.fn(), fileDetail: vi.fn(), footer: vi.fn(), deletionVectors: vi.fn(),
  inspectVector: vi.fn(), compare: vi.fn(), analytics: vi.fn(), storage: vi.fn(), sql: vi.fn(), scan: vi.fn(), compaction: vi.fn(), vacuum: vi.fn(), deleteImpact: vi.fn(),
  log: vi.fn(), logFile: vi.fn(), vectorBytes: vi.fn(), vectorRows: vi.fn(),
}))
vi.mock('@/api', async (importOriginal) => ({ ...(await importOriginal<typeof import('@/api')>()), deltaApi: api }))
vi.mock('@/components/charts/Chart', () => ({
  useChartTheme: () => ({ fg: '#000', muted: '#666', border: '#ccc', bg: '#fff', palette: ['#00f'] }),
  ChartCard: ({ title, summary }: { title: string; summary: string }) => <div><h3>{title}</h3><p>{summary}</p></div>,
}))
vi.mock('@/components/json/JsonViewer', () => ({ JsonViewer: ({ title }: { title?: string }) => <div>{title}</div> }))

const REF = '1~abc'
const summary = (over: Partial<DeltaSummary['counters']> = {}, log: Partial<DeltaSummary['log']> = {}): DeltaSummary => ({
  table: { ident: 'events', name: 'events', format: 'delta', schemas: [{ schema_id: 0, identifier_field_ids: [], fields: [
    { id: 1, name: 'id', type: 'long', required: true, doc: null, children: [], initial_default: null, write_default: null },
    { id: 2, name: 'region', type: 'string', required: false, doc: null, children: [], initial_default: null, write_default: null },
    { id: 3, name: 'tags', type: 'array<string>', required: false, doc: null, children: [], initial_default: null, write_default: null },
  ] }] },
  protocol: { min_reader_version: 3, min_writer_version: 7, reader_features: ['deletionVectors'], writer_features: ['deletionVectors', 'appendOnly'] },
  column_mapping_mode: 'none', partition_columns: ['region'], configuration: { 'delta.enableDeletionVectors': 'true' },
  retention: { deleted_file_retention_hours: 168, log_retention_hours: null, target_file_bytes: 1024 * 1024 * 1024 },
  counters: { versions_loaded: 7, first_version: 0, latest_version: 6, data_files: 5, total_bytes: 6507, total_records: 105, records_complete: true, files_without_row_counts: 0, deletion_vector_files: 2, deleted_rows_in_vectors: 5, tombstones: 1, schema_revisions: 1, ...over },
  log: { checkpoint_versions: [4], latest_checkpoint: 4, commits_since_checkpoint: 2, history_complete: true, history_note: null, loaded_from_checkpoint: null, ...log },
  current_version: { id: '6', timestamp_ms: 1_800_000_000_000, operation: 'DELETE' },
}) as unknown as DeltaSummary

const version = (id: string, op: string, over: Partial<DeltaVersion> = {}): DeltaVersion => ({
  version_id: id, parent_id: null, timestamp_ms: 1_800_000_000_000 + Number(id) * 1000, operation: op, summary: {}, schema_id: 0, added_files: 1, removed_files: 0, added_records: 5, total_records: 100,
  total_bytes: 1000, total_data_files: 3, total_delete_files: 0, refs: [], is_current: id === '6', is_checkpoint: false, ...over,
})
const VERSIONS = [version('6', 'DELETE'), version('5', 'DELETE'), version('4', 'DELETE', { is_checkpoint: true }), version('0', 'WRITE')]

const file = (path: string, over: Record<string, unknown> = {}) => ({
  path, uri: `file:///t/${path}`, size_bytes: 1200, partition: { region: 'EU' }, partition_key: 'region=EU', modification_time_ms: 1, data_change: true, num_records: 50, logical_records: 47, version_added: 4,
  version_changed: 5, has_deletion_vector: true, deleted_rows: 3, deleted_ratio: 0.06, has_stats: true, external: false, deletion_vector_error: null, ...over,
})

function Where() { const l = useLocation(); return <div data-testid="where">{l.search}</div> }

function renderTab(tab?: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[`/t/${REF}/delta${tab ? `?tab=${tab}` : ''}`]}>
          <Routes><Route path="/t/:tableRef/delta" element={<><DeltaPage /><Where /></>} /></Routes>
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  Object.values(api).forEach((m) => m.mockReset())
  useSelectionStore.setState({ snapshotByTable: {} })
  api.summary.mockResolvedValue(summary())
  api.versions.mockResolvedValue({ items: VERSIONS, total: 4, offset: 0, limit: 25 })
})

describe('Delta Explorer', () => {
  it('opens on the overview with counters, protocol features and log status', async () => {
    renderTab()
    expect(await screen.findByText('Current version')).toBeInTheDocument()
    expect(screen.getByText('105')).toBeInTheDocument()
    expect(screen.getAllByText('deletionVectors').length).toBeGreaterThan(0)
    expect(screen.getByText('region')).toBeInTheDocument()
    expect(screen.getByText('version 0 (full history)')).toBeInTheDocument()
    expect(screen.getByText('Not specified; writer default unknown')).toBeInTheDocument()
    expect(screen.queryByText(/Partial history/)).not.toBeInTheDocument()
  })

  it('shows the configured checkpoint interval without assuming the writer honors it', async () => {
    api.summary.mockResolvedValue({ ...summary(), configuration: { 'delta.checkpointInterval': '10' } })
    renderTab()
    expect(await screen.findByText('10 commits (table property)')).toBeInTheDocument()
    expect(screen.getByText(/writer may use a different default or not honor/)).toBeInTheDocument()
  })

  it('reports an invalid checkpoint interval rather than claiming a default', async () => {
    api.summary.mockResolvedValue({ ...summary(), configuration: { 'delta.checkpointInterval': '0' } })
    renderTab()
    expect(await screen.findByText('Invalid table property: 0')).toBeInTheDocument()
  })

  it('warns when only part of the history is available and when row counts are incomplete', async () => {
    api.summary.mockResolvedValue(summary({ records_complete: false, total_records: null, files_without_row_counts: 2, first_version: 4 }, { history_complete: false, history_note: 'History starts at checkpoint version 4; earlier versions are not loaded.', loaded_from_checkpoint: 4 }))
    renderTab()
    expect(await screen.findByText(/Partial history/)).toBeInTheDocument()
    expect(screen.getByText(/History starts at checkpoint version 4/)).toBeInTheDocument()
    expect(screen.getByText('Unknown')).toBeInTheDocument()
    expect(screen.getByText('2 files have no row count')).toBeInTheDocument()
    expect(screen.getByText('checkpoint 4')).toBeInTheDocument()
  })

  it('shows an error panel when the summary cannot be loaded', async () => {
    api.summary.mockRejectedValue(new Error('Delta log is missing version 3'))
    renderTab()
    expect(await screen.findByText(/Delta log is missing version 3/)).toBeInTheDocument()
  })

  it('keeps the selected section in the URL and falls back to the overview for unknown ones', async () => {
    api.schema.mockResolvedValue({ current_schema_id: 0, column_mapping_mode: 'none', note: null, history: [], items: [{ schema_id: 0, fields: [], introduced_in_version: 0, partition_columns: [] }] })
    renderTab('bogus')
    expect(await screen.findByText('Current version')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: 'Schema' }))
    expect(screen.getByTestId('where')).toHaveTextContent('tab=schema')
    expect(await screen.findByText('Current schema')).toBeInTheDocument()
  })

  it('lists every explorer section as a tab', async () => {
    renderTab()
    await screen.findByText('Current version')
    const names = screen.getAllByRole('tab').map((t) => t.textContent)
    expect(names).toEqual(['Overview', 'History', 'Log files', 'Schema', 'Files', 'Deletion vectors', 'Compare', 'Analytics', 'Storage', 'What-if planner', 'SQL'])
  })
})

describe('Schema and history', () => {
  it('renders nested columns, nullability and the evolution table', async () => {
    api.schema.mockResolvedValue({
      current_schema_id: 1, column_mapping_mode: 'none', note: 'Without column mapping Delta has no stable field ids.',
      history: [{ field_id: 4, change: 'added', old_name: null, new_name: 'note', old_type: null, new_type: 'string', version_id: '1' }],
      items: [{ schema_id: 1, introduced_in_version: 1, partition_columns: ['region'], fields: [
        { id: 1, name: 'id', type: 'long', required: true, doc: 'primary key', children: [] },
        { id: 2, name: 'address', type: 'struct<city: string>', required: false, doc: null, children: [{ id: 3, name: 'city', type: 'string', required: false, doc: null, children: [] }] },
      ] }],
    })
    renderTab('schema')
    expect(await screen.findByText('primary key')).toBeInTheDocument()
    expect(screen.getByText('city')).toBeInTheDocument()
    expect(screen.getByText('required')).toBeInTheDocument()
    expect(screen.getByText(/no stable field ids/)).toBeInTheDocument()
    expect(screen.getByText('added')).toBeInTheDocument()
    expect(screen.getByText('note')).toBeInTheDocument()
  })

  it('shows commit details for a selected version and lets it drive the other tabs', async () => {
    api.version.mockResolvedValue({
      version: version('5', 'DELETE', { summary: { 'param.predicate': 'id < 3', 'metric.num_removed_files': '1' } }), is_checkpoint: false,
      commit_info: { engineInfo: 'delta-rs', readVersion: 4, isolationLevel: 'Serializable' }, action_counts: { add: 1, remove: 1, commitInfo: 1 },
      added_files: [file('region=EU/a.parquet')], removed_files: [file('region=EU/b.parquet', { has_deletion_vector: false, deleted_rows: 0 })], added_total: 1, removed_total: 1, files_truncated: false,
      schema_changes: [], configuration_changes: { 'delta.appendOnly': { old: null, new: 'true' } }, protocol: {}, raw_actions: [{ commitInfo: {} }], raw_actions_truncated: false,
    })
    renderTab('history')
    await screen.findByRole('table', { name: 'Delta commit history' })
    const row = screen.getAllByRole('row').find((r) => within(r).queryAllByRole('cell')[0]?.textContent === '5')!
    fireEvent.click(row)
    expect(await screen.findByTestId('delta-version-detail')).toBeInTheDocument()
    expect(screen.getByText('delta-rs')).toBeInTheDocument()
    expect(screen.getByText('predicate')).toBeInTheDocument()
    expect(screen.getByText('delta.appendOnly')).toBeInTheDocument()
    expect(api.version).toHaveBeenCalledWith(REF, '5')
    await userEvent.click(screen.getByRole('button', { name: 'Use this version in other tabs' }))
    expect(useSelectionStore.getState().snapshotByTable[REF]).toBe('5')
    expect(screen.getByTestId('where').previousSibling).toHaveTextContent('viewing version 5')
  })

  it('marks checkpoint and current versions and pages through older commits', async () => {
    api.versions.mockResolvedValue({ items: VERSIONS, total: 60, offset: 0, limit: 25 })
    renderTab('history')
    expect(await screen.findByText('checkpoint')).toBeInTheDocument()
    expect(screen.getByText('current')).toBeInTheDocument()
    expect(screen.getByText('60 versions')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Newer' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Older' }))
    await waitFor(() => expect(api.versions).toHaveBeenCalledWith(REF, 25, 25, undefined))
  })
})

describe('Transaction log files', () => {
  const logFile = (name: string, over: Record<string, unknown> = {}) => ({
    name, path: `file:///t/_delta_log/${name}`, kind: 'commit', label: 'JSON commit', version: 6, end_version: null, part: null, parts: null, format: 'json', size_bytes: 1288, mtime_ms: 1_800_000_000_000,
    state: 'replayed', note: '3 actions read', actions: 3, commit_time_ms: 1_800_000_000_000, ...over,
  })
  const listing = (items: unknown[], summary: Record<string, unknown> = {}) => ({
    items, truncated: false, log_location: 'file:///t/_delta_log',
    summary: { files: items.length, bytes: 20000, commits: 7, checkpoint_versions: [4], latest_checkpoint: 4, first_commit_file: 0, latest_commit_file: 6, missing_commit_files: [], crc_files: 0, compacted_files: 0, has_last_checkpoint: true, loaded_from_checkpoint: null, history_complete: true, ...summary },
  })

  it('lists commits, checkpoints and the marker file with the role each plays', async () => {
    api.log.mockResolvedValue(listing([
      logFile('00000000000000000006.json'),
      logFile('00000000000000000004.checkpoint.parquet', { kind: 'checkpoint', label: 'checkpoint', version: 4, part: 1, parts: 1, format: 'parquet', state: 'available', note: 'not needed: the full commit history was replayed', actions: null, size_bytes: 15046 }),
      logFile('_last_checkpoint', { kind: 'last_checkpoint', label: '_last_checkpoint', version: null, state: 'informational', note: '', actions: null, size_bytes: 61 }),
    ]))
    renderTab('log')
    expect(await screen.findByText('00000000000000000004.checkpoint.parquet')).toBeInTheDocument()
    expect(screen.getByText('_last_checkpoint', { selector: 'span.font-mono' })).toBeInTheDocument()
    expect(screen.getByText('replayed')).toBeInTheDocument()
    expect(screen.getByText('available')).toBeInTheDocument()
    expect(screen.getByText('latest at version 4')).toBeInTheDocument()
    expect(screen.getByText('present')).toBeInTheDocument()
    expect(screen.getByText('3 of 3 files'.replace('3 of 3', '3 of 3'))).toBeInTheDocument()
  })

  it('filters by file type and name', async () => {
    api.log.mockResolvedValue(listing([logFile('00000000000000000006.json'), logFile('00000000000000000004.checkpoint.parquet', { kind: 'checkpoint', label: 'checkpoint', version: 4, state: 'available', actions: null })]))
    renderTab('log')
    await screen.findByText('00000000000000000006.json')
    await userEvent.selectOptions(screen.getByLabelText('Filter by file type'), 'checkpoint')
    expect(screen.queryByText('00000000000000000006.json')).not.toBeInTheDocument()
    expect(screen.getByText('00000000000000000004.checkpoint.parquet')).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('Filter by file type'), '')
    await userEvent.type(screen.getByLabelText('Filter by file name'), 'zzz')
    expect(await screen.findByText('No log files match.')).toBeInTheDocument()
  })

  it('opens a commit file and a checkpoint to show what is inside', async () => {
    api.log.mockResolvedValue(listing([logFile('00000000000000000006.json'), logFile('00000000000000000004.checkpoint.parquet', { kind: 'checkpoint', label: 'checkpoint', version: 4, state: 'baseline', actions: null })]))
    api.logFile.mockImplementation((_r: string, name: string) => Promise.resolve(name.endsWith('.json')
      ? { name, path: `file:///t/_delta_log/${name}`, kind: 'commit', label: 'JSON commit', version: 6, size_bytes: 1288, mtime_ms: 1, content_type: 'actions', action_counts: { add: 1, remove: 1, commitInfo: 1 }, total: 3, truncated: false, actions: [{ commitInfo: {} }] }
      : { name, path: `file:///t/_delta_log/${name}`, kind: 'checkpoint', label: 'checkpoint', version: 4, size_bytes: 15046, mtime_ms: 1, content_type: 'checkpoint', rows_total: 8, row_groups: 1, action_counts: { add: 5, protocol: 1 },
          columns: [{ name: 'add', type: 'struct<path: string>' }], rows: [{ protocol: {} }], truncated: false, is_baseline: true }))
    renderTab('log')
    fireEvent.click((await screen.findByText('00000000000000000006.json')).closest('tr')!)
    const commit = await screen.findByTestId('delta-log-content')
    expect(commit).toHaveTextContent('3 action(s): 1 add, 1 remove, 1 commitInfo')
    expect(api.logFile).toHaveBeenCalledWith(REF, '00000000000000000006.json')
    fireEvent.click(screen.getByText('00000000000000000004.checkpoint.parquet').closest('tr')!)
    await waitFor(() => expect(screen.getByTestId('delta-log-content')).toHaveTextContent('table was rebuilt from this'))
    expect(screen.getByTestId('delta-log-content')).toHaveTextContent('5 add, 1 protocol')
    expect(screen.getByTestId('delta-log-content')).toHaveTextContent('struct<path: string>')
  })

  it('warns about missing commit files and about a table rebuilt from a checkpoint', async () => {
    api.log.mockResolvedValue(listing([logFile('00000000000000000006.json')], { missing_commit_files: [3, 4], loaded_from_checkpoint: 2, history_complete: false }))
    renderTab('log')
    expect(await screen.findByText(/Commit files are missing/)).toBeInTheDocument()
    expect(screen.getByText(/version\(s\) 3, 4/)).toBeInTheDocument()
    expect(screen.getByText(/rebuilt from checkpoint 2/)).toBeInTheDocument()
  })

  it('shows an unreadable file as an error instead of hiding it', async () => {
    api.log.mockResolvedValue(listing([logFile('00000000000000000007.json', { state: 'not read', note: 'not loaded', actions: null })]))
    api.logFile.mockRejectedValue(new Error('00000000000000000007.json is not valid JSON'))
    renderTab('log')
    fireEvent.click((await screen.findByText('00000000000000000007.json')).closest('tr')!)
    expect(await screen.findByText(/is not valid JSON/)).toBeInTheDocument()
  })
})

describe('Files and deletion vectors', () => {
  beforeEach(() => {
    api.files.mockResolvedValue({ items: [file('region=EU/part-1.parquet'), file('region=US/part-2.parquet', { has_deletion_vector: false, deleted_rows: 0, deleted_ratio: null, has_stats: false })], total: 2, offset: 0, limit: 50, version: '6' })
  })

  it('lists files with deleted-row badges and refetches when filtered', async () => {
    renderTab('files')
    expect(await screen.findByText('region=EU/part-1.parquet')).toBeInTheDocument()
    expect(screen.getByText('3 (6%)')).toBeInTheDocument()
    expect(screen.getByText('none')).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('Deletion vector'), 'yes')
    await waitFor(() => expect(api.files).toHaveBeenLastCalledWith(REF, expect.objectContaining({ has_deletion_vector: true, offset: 0 })))
    await userEvent.type(screen.getByLabelText('Path contains'), 'part-1')
    await waitFor(() => expect(api.files).toHaveBeenLastCalledWith(REF, expect.objectContaining({ path: 'part-1' })))
  })

  it('shows removed (inactive) files with the version that removed them', async () => {
    renderTab('files')
    await screen.findByText('region=EU/part-1.parquet')
    expect(api.files).toHaveBeenLastCalledWith(REF, expect.objectContaining({ status: 'active' }))
    expect(screen.queryByText('Removed in')).not.toBeInTheDocument()
    api.files.mockResolvedValue({ items: [file('region=EU/old-0.parquet', { status: 'removed', removed_in_version: 4, version_added: 0 }), file('region=EU/part-1.parquet', { status: 'active' })], total: 2, offset: 0, limit: 50, version: '6' })
    await userEvent.selectOptions(screen.getByLabelText('Show'), 'all')
    await waitFor(() => expect(api.files).toHaveBeenLastCalledWith(REF, expect.objectContaining({ status: 'all', offset: 0 })))
    expect(await screen.findByText('region=EU/old-0.parquet')).toBeInTheDocument()
    expect(screen.getByText('Removed in')).toBeInTheDocument()
    const row = screen.getByText('region=EU/old-0.parquet').closest('tr')!
    expect(within(row).getByText('removed')).toBeInTheDocument()
    expect(within(row).getByText('4')).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('Show'), 'removed')
    await waitFor(() => expect(api.files).toHaveBeenLastCalledWith(REF, expect.objectContaining({ status: 'removed' })))
  })

  it('groups files by partition', async () => {
    api.groups.mockResolvedValue({ items: [{ key: 'region=EU', files: 3, bytes: 3000, records: 120, avg: 1000 }], total: 1, offset: 0, limit: 50, version: '6', grouped_by: 'partition' })
    renderTab('files')
    await screen.findByText('region=EU/part-1.parquet')
    await userEvent.selectOptions(screen.getByLabelText('Group by'), 'partition')
    expect(await screen.findByText('region=EU')).toBeInTheDocument()
    expect(api.groups).toHaveBeenLastCalledWith(REF, expect.objectContaining({ group_by: 'partition' }))
  })

  it('shows file detail, flags a file missing from storage and reads the Parquet footer on demand', async () => {
    api.fileDetail.mockResolvedValue({ path: 'region=EU/part-1.parquet', state: 'live', history: [{ version: 4, action: 'add', timestamp_ms: 1, operation: 'DELETE', size_bytes: 1, data_change: true, deletion_vector: null }, { version: 5, action: 'add', timestamp_ms: 2, operation: 'DELETE', size_bytes: 1, data_change: true, deletion_vector: { cardinality: 3 } }],
      file: file('region=EU/part-1.parquet', { stats: { numRecords: 50 } }), storage: { exists: false } })
    api.footer.mockResolvedValue({ num_rows: 50 })
    renderTab('files')
    fireEvent.click((await screen.findByText('region=EU/part-1.parquet')).closest('tr')!)
    const detail = await screen.findByTestId('delta-file-detail')
    expect(within(detail).getByText('live')).toBeInTheDocument()
    expect(screen.getByTestId('delta-file-storage')).toHaveTextContent('missing')
    expect(within(detail).getByText('3 rows')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Inspect Parquet footer' }))
    expect(await screen.findByText('Parquet footer')).toBeInTheDocument()
    expect(api.footer).toHaveBeenCalledWith(REF, 'region=EU/part-1.parquet')
  })

  it('verifies a deletion vector bitmap and shows each check', async () => {
    api.deletionVectors.mockResolvedValue({ version: '6', files_with_vectors: 1, deleted_rows: 3, truncated: false,
      items: [{ ...file('region=EU/part-1.parquet'), location: 'file:///t/deletion_vector_x.bin', storage_type: 'file (relative)' }] })
    api.inspectVector.mockResolvedValue({ path: 'region=EU/part-1.parquet', live: true, descriptor: {}, num_records: 50,
      decoded: { cardinality: 3, max_position: 2, ranges: [[0, 2]], crc_valid: true, size_valid: true, cardinality_matches: true, max_row_index_matches: null, healthy: true } })
    renderTab('vectors')
    expect(await screen.findByText(/file\(s\) carry vectors, hiding 3 rows/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Verify bitmap' }))
    const result = await screen.findByTestId('delta-dv-result')
    expect(within(result).getByText('verified')).toBeInTheDocument()
    expect(result).toHaveTextContent('Checksum: valid')
    expect(result).toHaveTextContent('Deleted row ranges: 0–2')
  })

  it('displays raw vector bytes and deleted row values on request', async () => {
    api.deletionVectors.mockResolvedValue({ version: '6', files_with_vectors: 1, deleted_rows: 1, truncated: false,
      items: [{ ...file('part-1.parquet'), location: 'file:///t/dv.bin', storage_type: 'file (relative)' }] })
    api.vectorBytes.mockResolvedValue({ version: '6', kind: 'file', size_bytes: 3, shown_bytes: 3, hex: '0102ff', truncated: false })
    api.vectorRows.mockResolvedValue({ version: '6', data_file: 'part-1.parquet', rows: [{ position: 0, values: { x1: 5 } }], total_deleted: 1, truncated: false, scan_limit_reached: false, partition: {} })
    renderTab('vectors')
    await userEvent.click(await screen.findByRole('button', { name: 'Show raw bytes' }))
    expect(await screen.findByText('01 02 ff')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Show deleted rows' }))
    expect(await screen.findByText('Deleted row values')).toBeInTheDocument()
    expect(api.vectorRows).toHaveBeenCalledWith(REF, 'part-1.parquet', '6')
    expect(api.vectorBytes).toHaveBeenCalledWith(REF, 'part-1.parquet', '6')
  })

  it('reports an inconsistent vector and an unreadable one', async () => {
    api.deletionVectors.mockResolvedValue({ version: '6', files_with_vectors: 2, deleted_rows: 5, truncated: false,
      items: [{ ...file('a.parquet'), location: null, storage_type: 'inline' }, { ...file('b.parquet'), location: 'file:///x.bin', storage_type: 'file (relative)' }] })
    api.inspectVector.mockResolvedValueOnce({ path: 'a.parquet', live: true, descriptor: {}, num_records: 50, decoded: { cardinality: 2, max_position: 6, ranges: [[5, 6]], crc_valid: false, size_valid: true, cardinality_matches: false, max_row_index_matches: false, healthy: false } })
      .mockResolvedValueOnce({ path: 'b.parquet', live: true, descriptor: {}, num_records: 50, error: { code: 'unreadable', message: 'The bitmap file is missing' } })
    renderTab('vectors')
    const buttons = await screen.findAllByRole('button', { name: 'Verify bitmap' })
    await userEvent.click(buttons[0]!)
    expect(await screen.findByText('inconsistent')).toBeInTheDocument()
    expect(screen.getByText(/Checksum: MISMATCH/)).toBeInTheDocument()
    await userEvent.click(buttons[1]!)
    expect(await screen.findByText(/The bitmap file is missing/)).toBeInTheDocument()
  })

  it('says so when there are no deletion vectors', async () => {
    api.deletionVectors.mockResolvedValue({ version: '6', files_with_vectors: 0, deleted_rows: 0, items: [], truncated: false })
    renderTab('vectors')
    expect(await screen.findByText(/No active file has a deletion vector/)).toBeInTheDocument()
  })
})

describe('Compare, analytics, storage and SQL', () => {
  it('defaults to the latest version against its predecessor and renders the differences', async () => {
    api.compare.mockResolvedValue({
      from_version: '5', to_version: '6', direction: 'forward', versions_between: 1, operations_between: { DELETE: 1 },
      totals: { from: { files: 5, bytes: 1000, records: 110, deletion_vector_files: 1, deleted_rows: 3 }, to: { files: 5, bytes: 1000, records: 108, deletion_vector_files: 2, deleted_rows: 5 }, delta: { files: 0, bytes: 0, records: -2, deletion_vector_files: 1, deleted_rows: 2 } },
      added_files: [], removed_files: [], added_total: 0, removed_total: 0, truncated: false,
      deletion_vector_changes: [{ path: 'region=US/x.parquet', deleted_rows_before: 0, deleted_rows_after: 2, num_records: 50 }], deletion_vector_changes_total: 1,
      schema_changes: [], partition_columns: { from: ['region'], to: ['region'], changed: false }, configuration_changes: {}, protocol_changed: false, protocol: { from: {}, to: {} },
    })
    renderTab('compare')
    const button = await screen.findByRole('button', { name: 'Compare' })
    await waitFor(() => expect(button).toBeEnabled())
    expect(screen.getByLabelText('Compare to version')).toHaveValue('6')
    expect(screen.getByLabelText('Compare from version')).toHaveValue('5')
    await userEvent.click(button)
    const result = await screen.findByTestId('delta-compare-result')
    expect(api.compare).toHaveBeenCalledWith(REF, '5', '6')
    expect(result).toHaveTextContent('Deletion vector changes (1)')
    expect(result).toHaveTextContent('1 commit(s) between 5 and 6: 1 DELETE')
    expect(within(result).getByText('-2')).toBeInTheDocument()
  })

  it('renders analytics headline numbers and chart summaries', async () => {
    api.analytics.mockResolvedValue({ version: '6',
      files: { count: 5, bytes: 6507, min: 900, max: 1500, mean: 1300, median: 1250, p10: 900, p90: 1500, target_file_bytes: 1 << 30, histogram: [{ label: '< 1 MiB', min_bytes: 0, max_bytes: 1048576, files: 5, bytes: 6507 }] },
      partitions: { count: 3, top_by_files: [{ partition: 'region=EU', files: 3, bytes: 4000, records: 70 }], max_files: 3, median_files: 1, skew_ratio: 3 }, deletion_vectors: { files: 2, deleted_rows: 5, high_ratio_files: 1 },
      growth: [{ version: 0, timestamp_ms: 1, files: 2, bytes: 100, records: 100 }], commits: { per_day: [{ day: '2026-12-02', commits: 7 }], operations: [{ operation: 'WRITE', commits: 4 }, { operation: 'DELETE', commits: 3 }] } })
    renderTab('analytics')
    expect(await screen.findByText('File size distribution')).toBeInTheDocument()
    expect(screen.getByText('4 WRITE, 3 DELETE')).toBeInTheDocument()
    expect(screen.getByText(/the largest holds 3 files \(3\.0× the median\)/)).toBeInTheDocument()
    expect(screen.getByText('1 heavily deleted', { exact: false })).toBeInTheDocument()
  })

  it('runs the storage comparison only on request and lists problems', async () => {
    api.storage.mockResolvedValue({ listed: true, truncated: false, objects_listed: 12, live_files: 5, live_files_found: 4, missing_total: 1, missing_files: [{ path: 'region=AP/gone.parquet', size_bytes: 900 }],
      missing_dv_total: 0, missing_deletion_vectors: [], unreferenced_total: 1, unreferenced_bytes: 500, unreferenced: [{ path: 'file:///t/junk.parquet', size_bytes: 500, mtime_ms: 1 }],
      recent_unreferenced_skipped: 2, grace_hours: 72, removed_still_present_total: 1, removed_still_present_bytes: 1200, removed_still_present: [{ path: 'file:///t/old.parquet', size_bytes: 1200, deletion_timestamp_ms: 1 }] })
    renderTab('storage')
    expect(await screen.findByText('Not run yet')).toBeInTheDocument()
    expect(api.storage).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: /Run comparison/ }))
    const result = await screen.findByTestId('delta-storage-result')
    expect(result).toHaveTextContent('Missing data files (1)')
    expect(result).toHaveTextContent('region=AP/gone.parquet')
    expect(result).toHaveTextContent('2 newer ones are ignored')
    expect(result).toHaveTextContent('4 of 5')
  })

  it('reports a listing failure and a truncated listing', async () => {
    api.storage.mockResolvedValueOnce({ listed: false, listing_error: 'Access denied' })
    renderTab('storage')
    await userEvent.click(await screen.findByRole('button', { name: /Run comparison/ }))
    expect(await screen.findByText(/Could not list the table location: Access denied/)).toBeInTheDocument()
    api.storage.mockResolvedValueOnce({ listed: true, truncated: true, objects_listed: 1000000, live_files: 5, live_files_found: 5, missing_total: 0, unreferenced_total: 0, unreferenced_bytes: 0, removed_still_present_total: 0, removed_still_present_bytes: 0, grace_hours: 72 })
    await userEvent.click(screen.getByRole('button', { name: /Run again|Run comparison/ }))
    expect(await screen.findByText(/cut off at the object limit/)).toBeInTheDocument()
  })

  it('shows SQL templates per engine and flags statements that change the table', async () => {
    api.sql.mockImplementation((_ref: string, engine: string) => Promise.resolve({ engine, version: '6', table: 'events', disclaimer: 'Templates use documented syntax.', templates: [
      { id: 'read', title: 'Read the current table', sql: `SELECT * FROM ${engine}_t LIMIT 100`, notes: null, destructive: false },
      { id: 'restore', title: 'Restore the table', sql: 'RESTORE TABLE t TO VERSION AS OF 6', notes: 'Writes a new commit.', destructive: true }] }))
    renderTab('sql')
    expect(await screen.findByText('SELECT * FROM spark_t LIMIT 100')).toBeInTheDocument()
    expect(screen.getByText('changes the table')).toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'Teradata' })).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('SQL engine'), 'trino')
    expect(await screen.findByText('SELECT * FROM trino_t LIMIT 100')).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('SQL engine'), 'teradata')
    expect(await screen.findByText('SELECT * FROM teradata_t LIMIT 100')).toBeInTheDocument()
    expect(api.sql).toHaveBeenLastCalledWith(REF, 'teradata', undefined, undefined)
  })

  it('generates Teradata SQL for the supplied DATALAKE name and supports clearing it', async () => {
    api.sql.mockImplementation((_ref: string, engine: string, _version: string | undefined, datalake: string | undefined) => Promise.resolve({
      engine, version: '6', table: 'events', disclaimer: 'Check the SQL.', templates: [
        { id: 'read', title: 'Read', sql: `SELECT * FROM ${datalake ?? '<datalake>'}.db.t;`, notes: null, destructive: false },
      ],
    }))
    renderTab('sql')
    await userEvent.selectOptions(screen.getByLabelText('SQL engine'), 'teradata')
    expect(await screen.findByText('SELECT * FROM <datalake>.db.t;')).toBeInTheDocument()
    const input = screen.getByLabelText('Teradata DATALAKE name')
    await userEvent.type(input, 'ss255379_datalake_delta')
    expect(screen.queryByText('SELECT * FROM <datalake>.db.t;')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Generate SQL' }))
    expect(await screen.findByText('SELECT * FROM ss255379_datalake_delta.db.t;')).toBeInTheDocument()
    expect(api.sql).toHaveBeenLastCalledWith(REF, 'teradata', undefined, 'ss255379_datalake_delta')
    await userEvent.clear(input)
    await userEvent.click(screen.getByRole('button', { name: 'Generate SQL' }))
    expect(await screen.findByText('SELECT * FROM <datalake>.db.t;')).toBeInTheDocument()
  })
})

describe('What-if planners', () => {
  it('plans a scan with the entered predicate and shows the pruning funnel', async () => {
    api.scan.mockResolvedValue({ version: '6', total_candidate_files: 5, total_bytes: 6000, total_records: 105, skipped_by_partition: { files: 2, bytes: 2500 }, skipped_by_statistics: { files: 1, bytes: 1000 },
      remaining: { files: 2, bytes: 2500, records: 40 }, files_without_statistics: 1, remaining_files_with_deletion_vectors: 1, remaining_deleted_rows: 3, estimated_bytes_scanned: 2500, estimated_bytes_saved: 3500,
      pruning_ratio: 0.58, skipped_samples: [{ path: 'region=US/x.parquet', stage: 'partition', reason: 'partition region=US does not satisfy eq' }], disclaimer: 'Estimate from partition values.' })
    renderTab('planner')
    await screen.findByRole('button', { name: 'Plan scan' })
    await waitFor(() => expect(screen.getByLabelText('Scan column 1')).toHaveValue('id'))
    await userEvent.selectOptions(screen.getByLabelText('Scan column 1'), 'region')
    await userEvent.type(screen.getByLabelText('Scan value 1'), 'EU')
    await userEvent.click(screen.getByRole('button', { name: 'Plan scan' }))
    const result = await screen.findByTestId('delta-scan-result')
    expect(api.scan).toHaveBeenCalledWith(REF, [{ column: 'region', op: 'eq', value: 'EU' }], undefined)
    expect(result).toHaveTextContent('58.0%')
    expect(result).toHaveTextContent('1 of the remaining files carry deletion vectors')
    expect(within(result).getByText('partition')).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'tags' })).not.toBeInTheDocument()
  })

  it('uses the version chosen elsewhere and omits blank predicates', async () => {
    useSelectionStore.setState({ snapshotByTable: { [REF]: '3' } })
    api.scan.mockResolvedValue({ version: '3', total_candidate_files: 1, total_bytes: 1, total_records: 1, skipped_by_partition: { files: 0, bytes: 0 }, skipped_by_statistics: { files: 0, bytes: 0 }, remaining: { files: 1, bytes: 1, records: 1 },
      files_without_statistics: 0, remaining_files_with_deletion_vectors: 0, remaining_deleted_rows: 0, estimated_bytes_scanned: 1, estimated_bytes_saved: 0, pruning_ratio: 0, skipped_samples: [], disclaimer: 'x' })
    renderTab('planner')
    await userEvent.click(await screen.findByRole('button', { name: 'Remove predicate' }))
    await userEvent.click(screen.getByRole('button', { name: 'Plan scan' }))
    await waitFor(() => expect(api.scan).toHaveBeenCalledWith(REF, [], '3'))
  })

  it('simulates OPTIMIZE with converted units and explains what is skipped', async () => {
    api.compaction.mockResolvedValue({ version: '6', target_bytes: 134217728, min_file_bytes: 134217728, min_input_files: 2, files_before: 10, files_after: 4, files_rewritten: 8, files_written: 2, bytes_rewritten: 8000, estimated_bytes_written: 7900,
      table_bytes: 10000, rewrite_fraction: 0.8, partitions_affected: 2, partitions_total: 3, single_file_bins_skipped: 1, rewritten_files_with_deletion_vectors: 1, already_compact: false, deletion_vector_rewrite_ratio: 0.05,
      partitions: [{ partition: 'region=EU', files_before: 6, files_rewritten: 6, files_written: 1, bytes_rewritten: 6000, files_after: 1 }], notes: ['Delta OPTIMIZE rewrites small files.'], disclaimer: 'Estimate: assumes output size.' })
    renderTab('planner')
    await userEvent.click(await screen.findByRole('tab', { name: 'OPTIMIZE' }))
    await userEvent.type(await screen.findByLabelText(/Target size/), '128')
    await userEvent.clear(screen.getByLabelText(/Rewrite a lone file above/))
    await userEvent.type(screen.getByLabelText(/Rewrite a lone file above/), '10')
    await userEvent.click(screen.getByRole('button', { name: 'Simulate OPTIMIZE' }))
    const result = await screen.findByTestId('delta-compaction-result')
    expect(api.compaction).toHaveBeenCalledWith(REF, { version: undefined, target_bytes: 128 * 1024 * 1024, min_input_files: 2, dv_rewrite_ratio: 0.1 })
    expect(result).toHaveTextContent('10 → 4')
    expect(result).toHaveTextContent('Lone files are skipped (1 here)')
  })

  it('simulates VACUUM and warns about ending time travel', async () => {
    api.vacuum.mockResolvedValue({ mode: 'listing', retention_hours: 1, configured_retention_hours: 168, cutoff_ms: 1_800_000_000_000, now_ms: 1_800_000_003_600, deletable_files: 3, deletable_bytes: 2500, by_reason: {},
      samples: [{ path: 'file:///t/old.parquet', size_bytes: 1200, mtime_ms: 1, reason: 'removed from table', log_path: 'old.parquet' }], removed_files_in_log: 2, removed_files_past_retention: 2, removed_files_within_retention: 0, removed_bytes_within_retention: 0,
      next_files_become_deletable_ms: null, time_travel_impact: { versions_that_become_unreadable: 4, affected_versions: [0, 1, 2, 3], oldest_affected: 0, newest_affected: 3, earliest_fully_readable_version: 4, current_version_readable: true },
      warnings: ['Retention of 1 hours is below the 168-hour default.'], disclaimer: 'Simulation: VACUUM cannot be undone.' })
    renderTab('planner')
    await userEvent.click(await screen.findByRole('tab', { name: 'VACUUM' }))
    await userEvent.type(await screen.findByLabelText(/Retention \(hours\)/), '1')
    await userEvent.click(screen.getByRole('button', { name: 'Simulate VACUUM' }))
    const result = await screen.findByTestId('delta-vacuum-result')
    expect(api.vacuum).toHaveBeenCalledWith(REF, { retention_hours: 1, use_listing: true })
    expect(result).toHaveTextContent('Retention of 1 hours is below the 168-hour default.')
    expect(result).toHaveTextContent('earliest fully readable: v4')
    expect(result).toHaveTextContent('from object listing')
  })

  it('refuses to call the current version safe when VACUUM would affect it', async () => {
    api.vacuum.mockResolvedValue({ mode: 'log_only', retention_hours: 0, configured_retention_hours: null, cutoff_ms: 1, now_ms: 2, deletable_files: 1, deletable_bytes: 1, by_reason: {}, samples: [], removed_files_in_log: 1, removed_files_past_retention: 1, removed_files_within_retention: 0,
      removed_bytes_within_retention: 0, next_files_become_deletable_ms: null, time_travel_impact: { versions_that_become_unreadable: 1, affected_versions: [6], oldest_affected: 6, newest_affected: 6, earliest_fully_readable_version: 7, current_version_readable: false }, warnings: [], disclaimer: 'x' })
    renderTab('planner')
    await userEvent.click(await screen.findByRole('tab', { name: 'VACUUM' }))
    await userEvent.click(await screen.findByLabelText('List object storage'))
    await userEvent.click(screen.getByRole('button', { name: 'Simulate VACUUM' }))
    expect(await screen.findByText(/current version would be affected/)).toBeInTheDocument()
    expect(api.vacuum).toHaveBeenCalledWith(REF, { retention_hours: undefined, use_listing: false })
  })

  it('analyzes DELETE impact and distinguishes deletion vectors from rewrites', async () => {
    api.deleteImpact.mockResolvedValue({ version: '6', predicates: 1, mode: 'deletion_vectors', deletion_vectors_enabled: true, total_files: 5, files_untouched: 2, files_dropped: { files: 2, bytes: 2000, rows: 90 },
      files_possibly_affected: { files: 1, bytes: 1500, rows: 40 }, rows_deleted_lower_bound: 90, rows_deleted_upper_bound: 130, bytes_to_rewrite: 0, files_with_existing_deletion_vectors: 0, files_with_unknown_row_counts: 0,
      dropped_samples: [{ path: 'region=EU/a.parquet', size_bytes: 1, records: 45, partition: {}, has_deletion_vector: false }], possibly_affected_samples: [{ path: 'region=US/b.parquet', size_bytes: 1, records: 40, partition: {}, has_deletion_vector: true }],
      explanation: 'Files that may contain matching rows would receive a deletion vector, so no data is rewritten now.', disclaimer: 'Simulation.' })
    renderTab('planner')
    await userEvent.click(await screen.findByRole('tab', { name: 'DELETE impact' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Analyze impact' }))
    const result = await screen.findByTestId('delta-delete-result')
    expect(result).toHaveTextContent('90 – 130')
    expect(result).toHaveTextContent('deletion vectors are used')
    expect(result).toHaveTextContent('has vector')
    expect(api.deleteImpact).toHaveBeenCalledWith(REF, [{ column: 'id', op: 'eq', value: '' }], undefined)
  })
})
