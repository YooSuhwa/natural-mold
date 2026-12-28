import type { ToolTier, ToolTierUpdate } from '@/lib/types/guardrails'
import { apiFetch } from './client'
import { readToolDetail } from './tool-tier'
import type { RegistrationStatus } from '@/lib/types/approval'
import type { ToolApprovalToolV1 } from '@/lib/types/runtime-policy'
import type {
  ToolCreateRequest,
  ToolDefinition,
  ToolInstance,
  ToolPatchRequest,
  ToolRunResult,
} from '@/lib/types/tool'

export const toolsApi = {
  listTypes: () => apiFetch<ToolDefinition[]>('/api/tool-types'),
  getType: (key: string) => apiFetch<ToolDefinition>(`/api/tool-types/${key}`),

  list: (params?: { definition_key?: string; enabled?: boolean }) => {
    const search = new URLSearchParams()
    if (params?.definition_key) search.set('definition_key', params.definition_key)
    if (params?.enabled !== undefined) search.set('enabled', String(params.enabled))
    const qs = search.toString()
    return apiFetch<ToolInstance[]>(`/api/tools${qs ? `?${qs}` : ''}`)
  },
  get: async (id: string): Promise<ToolInstance> => {
    const { detail, tierVersion } = await readToolDetail<ToolInstance>(`/api/tools/${id}`)
    return { ...detail, tierVersion }
  },
  create: (data: ToolCreateRequest) =>
    apiFetch<ToolInstance>('/api/tools', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  update: (id: string, data: ToolPatchRequest) =>
    apiFetch<ToolInstance>(`/api/tools/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  delete: (id: string) => apiFetch<void>(`/api/tools/${id}`, { method: 'DELETE' }),
  setTier: (id: string, data: ToolTierUpdate, version: string) =>
    apiFetch<ToolTier>(`/api/tools/${id}/risk-tier`, {
      method: 'PUT',
      headers: { 'If-Match': version },
      body: JSON.stringify(data),
    }),
  setApprovalDefault: (id: string, value: ToolApprovalToolV1 | null) =>
    apiFetch<ToolInstance>(`/api/tools/${id}/approval-default`, {
      method: 'PUT',
      body: JSON.stringify({ default: value }),
    }),
  registration: (id: string) => apiFetch<RegistrationStatus>(`/api/tools/${id}/registration`),
  requestRegistration: (id: string) =>
    apiFetch<RegistrationStatus>(`/api/tools/${id}/registration`, { method: 'POST' }),

  run: (id: string, runtime_args: Record<string, unknown> = {}) =>
    apiFetch<ToolRunResult>(`/api/tools/${id}/run`, {
      method: 'POST',
      body: JSON.stringify({ runtime_args }),
    }),
}
