import {
  parseAppearanceRecord,
  type Appearance,
  type AppearanceRecord,
} from '@moldy/moldy-character/appearance'
import { apiFetch, apiUpload } from './client'
import type {
  Agent,
  AgentCreateRequest,
  AgentImageUpload,
  AgentSummary,
  AgentUpdateRequest,
  ToolManifestPreview,
} from '@/lib/types'

export const PROMPT_SECTIONS = [
  'author',
  'rules',
  'files',
  'skills',
  'unchecked_skills',
  'tools',
  'memory',
  'team',
  'privacy',
  'chat',
  'profile',
  'other',
] as const

export interface PromptEstimate {
  version: string | null
  estimated_tokens: number
  blocks: { origin: (typeof PROMPT_SECTIONS)[number]; text: string }[]
  tools: {
    key: string
    name?: string
    origin?: 'platform' | 'registered' | 'mcp' | 'builtin' | 'delegation'
    exposure: string
  }[]
  warnings: string[]
  excluded: { reason: string }[]
}
export interface AgentImageUploadRequest {
  image: Blob
  appearanceVersion: number
  captureVersion: number
  imageEtag: string
  replaceGenerated?: boolean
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
  ownerOnlyModels: (id: string) =>
    apiFetch<{ model_ids: string[]; fallback_ids: string[] }>(
      `/api/agents/${id}/owner-only-models`,
    ),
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
  appearance: async (id: string, signal?: AbortSignal): Promise<AppearanceRecord> =>
    parseAppearanceRecord(await apiFetch<unknown>(`/api/agents/${id}/appearance`, { signal }), id),
  saveAppearance: async (
    id: string,
    expectedVersion: number,
    appearance: Appearance | null,
  ): Promise<AppearanceRecord> =>
    parseAppearanceRecord(
      await apiFetch<unknown>(`/api/agents/${id}/appearance`, {
        method: 'PUT',
        body: JSON.stringify({ expected_version: expectedVersion, appearance }),
      }),
      id,
    ),
  uploadImage: (id: string, upload: AgentImageUploadRequest) => {
    const form = new FormData()
    form.append('file', upload.image, 'avatar.png')
    form.append('appearance_version', String(upload.appearanceVersion))
    form.append('capture_version', String(upload.captureVersion))
    if (upload.replaceGenerated) form.append('replace_generated', 'true')
    return apiUpload<AgentImageUpload>(
      `/api/agents/${id}/image`,
      form,
      undefined,
      undefined,
      'PUT',
      upload.imageEtag,
    )
  },
  toolManifestPreview: (id: string) =>
    apiFetch<ToolManifestPreview>(`/api/agents/${id}/tool-manifest-preview`),
}
