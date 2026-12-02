import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, buildQuery, errorMessage, onUnauthorized, request } from '@/api/client'

const jsonResponse = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } })

afterEach(() => vi.unstubAllGlobals())

describe('buildQuery', () => {
  it('skips empty values and repeats arrays', () => {
    expect(buildQuery({ a: 1, b: '', c: undefined, d: ['x', 'y'], e: false })).toBe('?a=1&d=x&d=y&e=false')
    expect(buildQuery({})).toBe('')
  })
})

describe('request', () => {
  it('sends cookies and the CSRF header only on state-changing calls', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(200, { ok: true })))
    vi.stubGlobal('fetch', fetchMock)
    await request('/x')
    await request('/x', { method: 'POST', body: { a: 1 } })
    const [, getInit] = fetchMock.mock.calls[0]
    const [, postInit] = fetchMock.mock.calls[1]
    expect(getInit.credentials).toBe('include')
    expect(getInit.headers['X-Requested-With']).toBeUndefined()
    expect(postInit.headers['X-Requested-With']).toBe('otflens')
    expect(postInit.body).toBe('{"a":1}')
    expect(JSON.stringify(fetchMock.mock.calls)).not.toMatch(/authorization/i) // tokens are never handled by the SPA
  })

  it('maps the standard error envelope to ApiError with message, hint and correlation id', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(403, { error: { code: 'path_not_authorized', message: 'Nope', hint: 'Use the table path', correlation_id: 'abc123' } })))
    const err = await request('/files').catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err).toMatchObject({ status: 403, code: 'path_not_authorized', hint: 'Use the table path', correlationId: 'abc123' })
    expect(errorMessage(err)).toMatchObject({ title: 'Nope', hint: 'Use the table path' })
  })

  it('reports network failures with an actionable hint', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('fetch failed')))
    const err = (await request('/x').catch((e) => e)) as ApiError
    expect(err.status).toBe(0)
    expect(err.hint).toMatch(/backend/i)
  })

  it('notifies listeners on 401 unless silent401 is set', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(401, { error: { code: 'authentication_failed', message: 'expired' } })))
    const listener = vi.fn()
    const off = onUnauthorized(listener)
    await request('/x').catch(() => undefined)
    expect(listener).toHaveBeenCalledTimes(1)
    await request('/x', { silent401: true }).catch(() => undefined)
    expect(listener).toHaveBeenCalledTimes(1)
    off()
  })

  it('returns undefined for 204 and text for text requests', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(new Response(null, { status: 204 })).mockResolvedValueOnce(new Response('# md', { status: 200, headers: { 'content-type': 'text/markdown' } })))
    expect(await request('/x', { method: 'DELETE' })).toBeUndefined()
    expect(await request('/g', { text: true })).toBe('# md')
  })
})
