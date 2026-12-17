import { apiFetch } from './client'
import type {
  Agent,
  AgentCreateRequest,
  AgentSummary,
  AgentUpdateRequest,
  ToolManifestPreview,
} from '@/lib/types'

export interface PromptEstimate {
  version: string | null
  estimated_tokens: number
  blocks: { origin: 'author' | 'tools' | 'calendar'; text: string }[]
  tools: {
    key: string
    name?: string
    origin?: 'platform' | 'registered' | 'mcp' | 'builtin' | 'delegation'
    exposure: string
  }[]
  warnings: string[]
  excluded: { reason: string }[]
}
export const agentsApi = {
  preview: (agentId: string, draft: AgentUpdateRequest, timezone: string, signal?: AbortSignal) =>
    apiFetch<PromptEstimate>('/api/agents/prompt-preview', {
      method: 'POST',
      signal,
      body: JSON.stringify({
        agent_id: agentId || null,
        draft,
        context: { entry: 'chat', timezone },
      }),
    }),
  list: () => apiFetch<Agent[]>('/api/agents'),
  summary: () => apiFetch<AgentSummary[]>('/api/agents/summary'),
  get: (id: string) => apiFetch<Agent>(`/api/agents/${id}`),
  create: (data: AgentCreateRequest) =>
    apiFetch<Agent>('/api/agents', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: string, data: AgentUpdateRequest, version?: string) =>
    apiFetch<Agent>(`/api/agents/${id}`, {
      method: 'PUT',
      headers: version ? { 'If-Match': '"' + version + '"' } : undefined,
      body: JSON.stringify(data),
    }),
  delete: (id: string) => apiFetch<void>(`/api/agents/${id}`, { method: 'DELETE' }),
  toggleFavorite: (id: string) =>
    apiFetch<Agent>(`/api/agents/${id}/favorite`, { method: 'PATCH' }),
  generateImage: (id: string) =>
    apiFetch<{ image_url: string }>(`/api/agents/${id}/image`, { method: 'POST' }),
  toolManifestPreview: (id: string) =>
    apiFetch<ToolManifestPreview>(`/api/agents/${id}/tool-manifest-preview`),
}
