import { apiFetch, apiFetchResponse, throwApiError } from './client'
import { tenantPath } from './tenant-admin'
import type {
  Connection,
  ConnectionCatalog,
  ConnectionProvider,
  ConnectionStart,
  ConnectionInitialStep,
  ConnectionCompletedStep,
  ConnectionUpdate,
  RevocationResult,
} from '@/lib/types/connections'

const root = '/api/connections'
const profile = (id: string) => `${root}/${encodeURIComponent(id)}`
const providers = (tenantId: string) => tenantPath(tenantId, '/connection-providers')

type Profile = Omit<Connection, 'version'>

async function versionOf(response: Response) {
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  const version = response.headers.get('etag')
  if (!version) throw new Error('Connection version missing')
  return version
}

async function advance<T extends ConnectionInitialStep | ConnectionCompletedStep>(
  path: string,
  data: object,
  previous: string,
): Promise<T> {
  const response = await apiFetchResponse(path, {
    method: 'POST',
    headers: { 'If-Match': previous },
    body: JSON.stringify(data),
  })
  const version = await versionOf(response)
  const step: T = await response.json()
  return { ...step, version }
}

export const connectionsApi = {
  catalog: () => apiFetch<ConnectionCatalog>(`${root}/catalog`),
  list: async (definitionKey?: string) => {
    const response = await apiFetchResponse(
      definitionKey ? `${root}?definition_key=${encodeURIComponent(definitionKey)}` : root,
    )
    const version = await versionOf(response)
    const rows: Profile[] = await response.json()
    return { items: rows.map((row) => ({ ...row, version })), version }
  },
  get: async (id: string) => {
    const response = await apiFetchResponse(profile(id))
    const version = await versionOf(response)
    const row: Profile = await response.json()
    return { ...row, version }
  },
  start: (input: ConnectionStart, version: string) =>
    advance<ConnectionInitialStep>(`${root}/start`, input, version),
  reconnect: (id: string, scopes: string[] | undefined, version: string) =>
    advance<ConnectionInitialStep>(`${profile(id)}/reconnect`, { scopes }, version),
  complete: (id: string, data: Record<string, unknown>, version: string) =>
    advance<ConnectionCompletedStep>(`${profile(id)}/complete`, { data }, version),
  update: (id: string, data: ConnectionUpdate, version: string) =>
    apiFetch<Profile>(profile(id), {
      method: 'PATCH',
      headers: { 'If-Match': version },
      body: JSON.stringify(data),
    }),
  remove: (id: string, version: string) =>
    apiFetch<RevocationResult>(profile(id), { method: 'DELETE', headers: { 'If-Match': version } }),
}

export const connectionProvidersApi = {
  list: async (tenantId: string) => {
    const response = await apiFetchResponse(providers(tenantId))
    if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
    const body: { items: ConnectionProvider[] } = await response.json()
    return { ...body, version: response.headers.get('etag') }
  },
  update: async (tenantId: string, key: string, enabled: boolean, version: string) => {
    const response = await apiFetchResponse(`${providers(tenantId)}/${encodeURIComponent(key)}`, {
      method: 'PUT',
      headers: { 'If-Match': version },
      body: JSON.stringify({ enabled }),
    })
    if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
    const item: ConnectionProvider = await response.json()
    return { item, version: response.headers.get('etag') }
  },
}
