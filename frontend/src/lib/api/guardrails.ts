import { apiFetch, apiFetchResponse, throwApiError } from './client'
import { tenantPath, tenantVersionHeader } from './tenant-admin'
import { readToolDetail } from './tool-tier'
import type {
  AgentGuardrails,
  AgentGuardrailsUpdate,
  ConversationGatePreferences,
  ConversationGatePreview,
  ConversationGateSettings,
  GateReviewBody,
  GateReviewItem,
  GateSummary,
  GuardrailPolicy,
  GuardrailPolicyUpdate,
  GuardrailTemplate,
  GuardrailTemplateCreate,
  GuardrailTemplateUpdate,
  GuardrailTemplateVersion,
  RegistrationSettings,
  RegistrationSettingsUpdate,
  ToolPolicy,
  ToolPolicyImpact,
  ToolPolicySaved,
  ToolPolicyTarget,
  ToolPolicyUpdate,
  ToolTier,
  ToolTierUpdate,
} from '@/lib/types/guardrails'

const base = (tenantId: string, rest = '') => tenantPath(tenantId, `/guardrails${rest}`)
const templatePath = (tenantId: string, id: string, rest = '') =>
  base(tenantId, `/templates/${encodeURIComponent(id)}${rest}`)

export const guardrailsApi = {
  getGateSummary: (tenantId: string) =>
    apiFetch<GateSummary>(tenantPath(tenantId, '/conversation-gate/summary')),
  getGateReviews: (conversationId: string) =>
    apiFetch<{ items: GateReviewItem[] }>(
      `/api/conversations/${encodeURIComponent(conversationId)}/gate-feedback`,
    ),
  submitGateReview: (conversationId: string, data: GateReviewBody, version: string) =>
    apiFetch<void>(`/api/conversations/${encodeURIComponent(conversationId)}/gate-feedback`, {
      headers: tenantVersionHeader(version),
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getConversationGate: (tenantId: string) =>
    apiFetch<ConversationGateSettings>(base(tenantId, '/conversation-gate')),
  previewConversationGate: (tenantId: string, draft: ConversationGatePreferences) =>
    apiFetch<ConversationGatePreview>(base(tenantId, '/conversation-gate/preview'), {
      method: 'POST',
      body: JSON.stringify(draft),
    }),
  putConversationGate: (tenantId: string, data: ConversationGatePreferences, version: string) =>
    apiFetch<ConversationGateSettings>(base(tenantId, '/conversation-gate'), {
      method: 'PUT',
      headers: tenantVersionHeader(version),
      body: JSON.stringify(data),
    }),
  getPolicy: (tenantId: string) => apiFetch<GuardrailPolicy>(base(tenantId)),
  putPolicy: (tenantId: string, data: GuardrailPolicyUpdate, version: string) =>
    apiFetch<GuardrailPolicy>(base(tenantId), {
      method: 'PUT',
      headers: tenantVersionHeader(version),
      body: JSON.stringify(data),
    }),
  listTemplates: (tenantId: string) => apiFetch<GuardrailTemplate[]>(base(tenantId, '/templates')),
  createTemplate: (tenantId: string, data: GuardrailTemplateCreate) =>
    apiFetch<GuardrailTemplate>(base(tenantId, '/templates'), {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateTemplate: (tenantId: string, id: string, data: GuardrailTemplateUpdate, version: string) =>
    apiFetch<GuardrailTemplate>(templatePath(tenantId, id), {
      method: 'PATCH',
      headers: tenantVersionHeader(version),
      body: JSON.stringify(data),
    }),
  publishTemplate: (tenantId: string, id: string, version: string) =>
    apiFetch<GuardrailTemplate>(templatePath(tenantId, id, '/publish'), {
      method: 'POST',
      headers: tenantVersionHeader(version),
    }),
  listVersions: (tenantId: string, id: string) =>
    apiFetch<GuardrailTemplateVersion[]>(templatePath(tenantId, id, '/versions')),
  revertTemplate: (tenantId: string, id: string, target: number, version: string) =>
    apiFetch<GuardrailTemplate>(templatePath(tenantId, id, '/revert'), {
      method: 'POST',
      headers: tenantVersionHeader(version),
      body: JSON.stringify({ version: target }),
    }),
  archiveTemplate: (tenantId: string, id: string, version: string) =>
    apiFetch<GuardrailTemplate>(templatePath(tenantId, id, '/archive'), {
      method: 'POST',
      headers: tenantVersionHeader(version),
    }),
}

const toolPolicyPath = (tenantId: string, key: string, rest = '') =>
  base(tenantId, `/tool-policies/${encodeURIComponent(key)}${rest}`)

export const toolPoliciesApi = {
  list: async (tenantId: string) => {
    const response = await apiFetchResponse(base(tenantId, '/tool-policies'))
    if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
    const body: { policies: ToolPolicy[] } = await response.json()
    return { ...body, version: response.headers.get('etag') }
  },
  targets: async (tenantId: string) => {
    const { detail, tierVersion } = await readToolDetail<ToolPolicyTarget[]>(
      base(tenantId, '/tool-policies/targets'),
    )
    return detail.map((target) => ({ ...target, tierVersion }))
  },
  save: (tenantId: string, key: string, data: ToolPolicyUpdate, version: string) =>
    apiFetch<ToolPolicySaved>(toolPolicyPath(tenantId, key), {
      method: 'PUT',
      headers: { 'If-Match': version },
      body: JSON.stringify(data),
    }),
  setTier: (tenantId: string, key: string, data: ToolTierUpdate, version: string) =>
    apiFetch<ToolTier>(base(tenantId, `/tool-tiers/${encodeURIComponent(key)}`), {
      method: 'PUT',
      headers: { 'If-Match': version },
      body: JSON.stringify(data),
    }),
  impact: (tenantId: string, key: string, data: ToolPolicyUpdate) =>
    apiFetch<ToolPolicyImpact>(toolPolicyPath(tenantId, key, '/impact'), {
      method: 'POST',
      body: JSON.stringify(data),
    }),
}

export const registrationApi = {
  get: (tenantId: string) => apiFetch<RegistrationSettings>(base(tenantId, '/registration')),
  put: (tenantId: string, data: RegistrationSettingsUpdate, version: string) =>
    apiFetch<RegistrationSettings>(base(tenantId, '/registration'), {
      method: 'PUT',
      headers: tenantVersionHeader(version),
      body: JSON.stringify(data),
    }),
}

const agentPath = (agentId: string) => `/api/agents/${encodeURIComponent(agentId)}/guardrails`

export const agentGuardrailsApi = {
  get: (agentId: string) => apiFetch<AgentGuardrails>(agentPath(agentId)),
  put: (agentId: string, data: AgentGuardrailsUpdate) =>
    apiFetch<AgentGuardrails>(agentPath(agentId), { method: 'PUT', body: JSON.stringify(data) }),
}
