export type ErrorBody = {
  code: string
  message: string
  hint?: string | null
  details?: Record<string, unknown>
  correlation_id?: string | null
}

/** Error thrown for every non-2xx API response (and network failures, with status 0). */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly hint: string | null
  readonly details: Record<string, unknown>
  readonly correlationId: string | null

  constructor(status: number, body: Partial<ErrorBody> & { message: string }) {
    super(body.message)
    this.name = 'ApiError'
    this.status = status
    this.code = body.code ?? 'error'
    this.hint = body.hint ?? null
    this.details = body.details ?? {}
    this.correlationId = body.correlation_id ?? null
  }
}

export const API_BASE: string = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? ''
export const API_PREFIX = `${API_BASE}/api/v1`

type Primitive = string | number | boolean | null | undefined
export type Query = Record<string, Primitive | Primitive[]>

export function buildQuery(q?: Query): string {
  if (!q) return ''
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) {
    if (v === undefined || v === null || v === '') continue
    if (Array.isArray(v)) v.forEach((x) => x !== undefined && x !== null && x !== '' && sp.append(k, String(x)))
    else sp.set(k, String(v))
  }
  const s = sp.toString()
  return s ? `?${s}` : ''
}

export function apiUrl(path: string, q?: Query): string {
  return `${API_PREFIX}${path}${buildQuery(q)}`
}

type Listener = (e: ApiError) => void
const unauthorizedListeners = new Set<Listener>()
/** Lets the auth store react to expired sessions without a circular import. */
export function onUnauthorized(fn: Listener): () => void {
  unauthorizedListeners.add(fn)
  return () => unauthorizedListeners.delete(fn)
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  query?: Query
  body?: unknown
  signal?: AbortSignal
  /** Parse the response as text instead of JSON. */
  text?: boolean
  /** Do not treat 401 as "session expired" (used by the session probe and login). */
  silent401?: boolean
}

async function parseError(res: Response): Promise<ApiError> {
  let body: Partial<ErrorBody> | undefined
  try {
    const j = (await res.json()) as { error?: Partial<ErrorBody>; detail?: unknown }
    body = j.error ?? (typeof j.detail === 'string' ? { message: j.detail } : undefined)
  } catch {
    /* non-JSON error body */
  }
  return new ApiError(res.status, {
    code: body?.code ?? `http_${res.status}`,
    message: body?.message ?? (res.statusText || `Request failed (${res.status})`),
    hint: body?.hint ?? null,
    details: body?.details,
    correlation_id: body?.correlation_id ?? res.headers.get('x-correlation-id'),
  })
}

/**
 * Thin fetch wrapper: cookie credentials, CSRF header on state-changing calls,
 * typed ApiError on failure. Tokens are never read or stored by the browser app.
 */
export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const method = opts.method ?? 'GET'
  const headers: Record<string, string> = { Accept: opts.text ? 'text/plain, text/markdown, */*' : 'application/json' }
  if (method !== 'GET') headers['X-Requested-With'] = 'otflens'
  let body: string | undefined
  if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(opts.body)
  }
  let res: Response
  try {
    res = await fetch(apiUrl(path, opts.query), { method, headers, body, credentials: 'include', signal: opts.signal })
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    throw new ApiError(0, { code: 'network_error', message: 'Cannot reach the OTF Lens API', hint: 'Check that the backend is running and reachable.' })
  }
  if (!res.ok) {
    const err = await parseError(res)
    if (res.status === 401 && !opts.silent401) unauthorizedListeners.forEach((l) => l(err))
    throw err
  }
  if (res.status === 204) return undefined as T
  if (opts.text) return (await res.text()) as T
  const ct = res.headers.get('content-type') ?? ''
  return (ct.includes('json') ? await res.json() : await res.text()) as T
}

export const get = <T>(path: string, query?: Query, signal?: AbortSignal) => request<T>(path, { query, signal })
export const post = <T>(path: string, body?: unknown, query?: Query) => request<T>(path, { method: 'POST', body, query })
export const put = <T>(path: string, body?: unknown) => request<T>(path, { method: 'PUT', body })
export const patch = <T>(path: string, body?: unknown) => request<T>(path, { method: 'PATCH', body })
export const del = <T = void>(path: string, query?: Query) => request<T>(path, { method: 'DELETE', query })

export function errorMessage(e: unknown): { title: string; hint?: string | null; code?: string; correlationId?: string | null } {
  if (e instanceof ApiError) return { title: e.message, hint: e.hint, code: e.code, correlationId: e.correlationId }
  if (e instanceof Error) return { title: e.message }
  return { title: 'Unexpected error' }
}
