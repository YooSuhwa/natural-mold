import { apiFetch } from './client'
import type {
  DiscoveredModel,
  ListModelsOptions,
  Model,
  ModelCreate,
  ModelKind,
  ModelTestPreviewRequest,
  ModelTestResponse,
  ModelUpdate,
} from '@/lib/types/model'

function buildListQuery(options?: ListModelsOptions): string {
  if (!options) return ''
  const params = new URLSearchParams()
  if (options.sort_by) params.set('sort_by', options.sort_by)
  if (options.order) params.set('order', options.order)
  if (options.include_hidden) params.set('include_hidden', 'true')
  if (options.kind) params.set('kind', options.kind)
  const qs = params.toString()
  return qs ? `?${qs}` : ''
}

export const modelsApi = {
  list: (options?: ListModelsOptions) => apiFetch<Model[]>(`/api/models${buildListQuery(options)}`),
  get: (id: string) => apiFetch<Model>(`/api/models/${id}`),
  create: (data: ModelCreate) =>
    apiFetch<Model>('/api/models', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  update: (id: string, data: ModelUpdate, version?: string) =>
    apiFetch<Model>(`/api/models/${id}`, {
      method: 'PATCH',
      headers: version ? { 'If-Match': version } : undefined,
      body: JSON.stringify(data),
    }),
  delete: (id: string) => apiFetch<void>(`/api/models/${id}`, { method: 'DELETE' }),

  discoverFromCredential: (credentialId: string, kind: ModelKind = 'chat') =>
    apiFetch<DiscoveredModel[]>(
      `/api/credentials/${credentialId}/discover-models${kind === 'chat' ? '' : `?kind=${kind}`}`,
      { method: 'POST' },
    ),

  testRegistered: (modelId: string, credentialId: string) =>
    apiFetch<ModelTestResponse>(
      `/api/models/${modelId}/test?credential_id=${encodeURIComponent(credentialId)}`,
      { method: 'POST' },
    ),

  testPreview: (payload: ModelTestPreviewRequest) =>
    apiFetch<ModelTestResponse>('/api/models/test-preview', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
}
