import { del, get, post, request, type Query } from './client'
import type {
  AdminUsers, AuthConfig, Capabilities, Connection, ConnectionInput, ConnectionTestResult, FavoriteItem, GuideItem, LoginResult,
  NamespaceItem, CatalogTable, OpenTableResult, RecentItem, SearchParams, SearchResult, User,
} from './types'

export const authApi = {
  config: () => get<AuthConfig>('/auth/config'),
  login: (username: string, password: string, provider: 'local' | 'ldap' = 'local') =>
    request<LoginResult>('/auth/login', { method: 'POST', body: { username, password, provider }, silent401: true }),
  logout: () => post<{ ok: boolean }>('/auth/logout'),
  me: () => request<User>('/auth/me', { silent401: true }),
  oidcLoginUrl: '/api/v1/auth/oidc/login',
}

export const systemApi = {
  capabilities: () => get<Capabilities>('/capabilities'),
  guides: () => get<{ items: GuideItem[] }>('/guides'),
  guide: (name: string) => request<string>(`/guides/${encodeURIComponent(name)}`, { text: true }),
}

export const connectionsApi = {
  list: () => get<{ items: Connection[] }>('/connections'),
  create: (body: ConnectionInput) => post<Connection>('/connections', body),
  update: (id: number, body: ConnectionInput) => request<Connection>(`/connections/${id}`, { method: 'PUT', body }),
  remove: (id: number) => del(`/connections/${id}`),
  test: (id: number, table?: string) => post<ConnectionTestResult>(`/connections/${id}/test`, table ? { table } : {}),
  testDraft: (body: ConnectionInput, table?: string) => post<ConnectionTestResult>('/connections/test', body, { table }),
  secrets: () => get<{ items: { name: string; ref: string; created_at: string }[] }>('/secrets'),
  namespaces: (id: number, parent?: string) => get<{ items: NamespaceItem[] }>(`/connections/${id}/namespaces`, { parent }),
  tables: (id: number, namespace: string) => get<{ items: CatalogTable[] }>(`/connections/${id}/tables`, { namespace }),
  openTable: (connection_id: number, ident: string) => post<OpenTableResult>('/tables/open', { connection_id, ident }),
  search: (p: SearchParams) => get<SearchResult>('/search/tables', p as Query),
  favorites: () => get<{ items: FavoriteItem[] }>('/favorites'),
  addFavorite: (table_ref: string, label?: string | null) => post<{ ok: boolean }>('/favorites', { table_ref, label }),
  removeFavorite: (table_ref: string) => del('/favorites', { table_ref }),
  recents: () => get<{ items: RecentItem[] }>('/recents'),
}

export const adminUsersApi = {
  list: () => get<AdminUsers>('/admin/users'),
}
