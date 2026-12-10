import { apiFetch } from './client'
import type { AgentCreateRequest } from '@/lib/types'

export type AssistantPanelKind = 'settings' | 'global'

export interface AssistantConversation {
  readonly conversation_id: string
  readonly runtime_agent_id: string
  readonly initial_message: string | null
}

export interface ManualAgentHandoffRequest {
  readonly client_request_id: string
  readonly agent: AgentCreateRequest
  readonly content: string
}

export function bindAssistantConversation(
  agentId: string,
  panel: AssistantPanelKind,
  signal?: AbortSignal,
) {
  return apiFetch<AssistantConversation>(
    `/api/agents/${encodeURIComponent(agentId)}/assistant/conversation/${panel}`,
    { method: 'PUT', signal },
  )
}

export function startManualAgentHandoff(body: string) {
  return apiFetch<AssistantConversation & { agent_id: string }>('/api/agents/manual-handoff', {
    method: 'POST',
    body,
  })
}
