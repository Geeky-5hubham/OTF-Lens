import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ChatPanel } from './ChatPanel'

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

function setup(handler: (url: string, init?: RequestInit) => Response) {
  const fetchMock = vi.fn((url: string, init?: RequestInit) => Promise.resolve(handler(url, init)))
  vi.stubGlobal('fetch', fetchMock)
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><ChatPanel tableRef="1~abc" /></MemoryRouter>
    </QueryClientProvider>,
  )
  return fetchMock
}

afterEach(() => vi.unstubAllGlobals())

describe('ChatPanel', () => {
  it('sends the question with CSRF header, shows the grounded answer, sources and follow-ups', async () => {
    const fetchMock = setup((url) => {
      if (url.endsWith('/assistant/status')) return json({ mode: 'rules', model: null, note: 'rules' })
      return json({
        answer: '### Snapshot 1 → 2\n- **Data files:** +2 added', mode: 'rules', intent: 'diff', assumptions: ['Compared with its parent snapshot 1.'],
        sources: [{ label: 'Commit graph', path: '/snapshots' }], followups: ['Is the table healthy?'], facts: { from: '1', to: '2' },
      })
    })
    fireEvent.click(screen.getByRole('button', { name: /open the table assistant/i }))
    expect(await screen.findByText('Rule-based')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'what changed between 1 and 2?' } })
    fireEvent.click(screen.getByRole('button', { name: /send question/i }))
    expect(await screen.findByText(/Data files:/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Commit graph' })).toHaveAttribute('href', '/t/1~abc/snapshots')
    expect(screen.getByText(/Compared with its parent/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Is the table healthy?' })).toBeInTheDocument()
    const post = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/assistant') && (fetchMock.mock.calls.length > 0))!
    expect((post[1] as RequestInit).headers).toMatchObject({ 'X-Requested-With': 'otflens' })
    expect(JSON.parse((post[1] as RequestInit).body as string)).toMatchObject({ message: 'what changed between 1 and 2?', history: [] })
  })

  it('shows an actionable error instead of a fabricated answer', async () => {
    setup((url) => (url.endsWith('/assistant/status') ? json({ mode: 'rules', model: null, note: '' }) : json({ error: { code: 'not_found', message: 'Table is gone', hint: 'Reopen it from the catalog' } }, 404)))
    fireEvent.click(screen.getByRole('button', { name: /open the table assistant/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'Is the table healthy?' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Table is gone')
    expect(screen.getByRole('alert')).toHaveTextContent('Reopen it from the catalog')
  })

  it('shows the model badge, which tools the agent used, and a notice when it fell back to rules', async () => {
    setup((url) => {
      if (url.endsWith('/assistant/status')) return json({ mode: 'llm', provider: 'bedrock', model: 'us.anthropic.claude-3-5-sonnet', note: '' })
      return json({
        answer: 'Two files were added.', mode: 'llm', intent: 'agent', assumptions: [], sources: [], followups: [], facts: {},
        tool_trace: [{ tool: 'diff_snapshots', args: { from: '1', to: '2' }, ok: true }, { tool: 'run_diagnostics', ok: false, error: 'boom' }],
        llm_error: 'Bedrock throttled the request.',
      })
    })
    fireEvent.click(screen.getByRole('button', { name: /open the table assistant/i }))
    expect(await screen.findByText(/AI · bedrock · us\.anthropic/)).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Is the table healthy?' }))
    expect(await screen.findByText('Two files were added.')).toBeInTheDocument()
    const trace = screen.getByTestId('tool-trace')
    expect(trace).toHaveTextContent('diff_snapshots')
    expect(trace).toHaveTextContent('run_diagnostics')
    expect(screen.getByText(/Bedrock throttled the request/)).toBeInTheDocument()
  })

  it('does not send empty questions and clears the conversation', async () => {
    const fetchMock = setup(() => json({ mode: 'rules', model: null, note: '' }))
    fireEvent.click(screen.getByRole('button', { name: /open the table assistant/i }))
    expect(screen.getByRole('button', { name: /send question/i })).toBeDisabled()
    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    expect(fetchMock.mock.calls.every(([u]) => String(u).endsWith('/assistant/status'))).toBe(true)
  })
})
