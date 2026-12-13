import { apiFetch } from './client'
import type {
  Conversation,
  ConversationListEnvelope,
  ConversationPageParams,
  ConversationUpdateRequest,
  ConversationWithAgent,
  ConversationWithAgentListEnvelope,
  DebugTraceDetailResponse,
  DebugTraceListResponse,
  FileItem,
  Message,
  MessagesEnvelope,
} from '@/lib/types'

function buildConversationPageSearch(
  params?: ConversationPageParams & { unread_only?: boolean },
): string {
  const search = new URLSearchParams()
  if (typeof params?.limit === 'number') search.set('limit', String(params.limit))
  if (params?.unread_only) search.set('unread_only', 'true')
  if (params?.cursor) search.set('cursor', params.cursor)
  if (params?.q) search.set('q', params.q)
  if (params?.sort) search.set('sort', params.sort)
  const qs = search.toString()
  return qs ? `?${qs}` : ''
}

export const conversationsApi = {
  createSideChat: (conversationId: string) =>
    apiFetch<Conversation>(`/api/conversations/${conversationId}/side-chats`, { method: 'POST' }),
  saveSideChat: (conversationId: string) =>
    apiFetch<Conversation>(`/api/conversations/${conversationId}/side-chats/save`, {
      method: 'POST',
    }),
  list: (agentId: string) => apiFetch<Conversation[]>(`/api/agents/${agentId}/conversations`),
  page: (agentId: string, params?: ConversationPageParams) =>
    apiFetch<ConversationListEnvelope>(
      `/api/agents/${agentId}/conversations/page${buildConversationPageSearch(params)}`,
    ),
  globalPage: (params?: ConversationPageParams & { unread_only?: boolean }) =>
    apiFetch<ConversationWithAgentListEnvelope>(
      `/api/conversations/page${buildConversationPageSearch(params)}`,
    ),
  get: (conversationId: string) =>
    apiFetch<ConversationWithAgent>(`/api/conversations/${conversationId}`),
  create: (agentId: string, title?: string) =>
    apiFetch<Conversation>(`/api/agents/${agentId}/conversations`, {
      method: 'POST',
      body: JSON.stringify({ title }),
    }),
  createDraft: (agentId: string) =>
    apiFetch<Conversation>(`/api/agents/${agentId}/conversations/draft`, {
      method: 'POST',
      body: JSON.stringify({}),
    }),
  createSettingsTest: (agentId: string, requestId: string, signal: AbortSignal) =>
    apiFetch<Conversation>(
      `/api/agents/${encodeURIComponent(agentId)}/conversations/settings-test`,
      {
        method: 'POST',
        body: JSON.stringify({ request_id: requestId }),
        signal,
      },
    ),
  update: (conversationId: string, data: ConversationUpdateRequest) =>
    apiFetch<Conversation>(`/api/conversations/${conversationId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  markRead: (conversationId: string) =>
    apiFetch<Conversation>(`/api/conversations/${conversationId}/read`, {
      method: 'POST',
    }),
  delete: (conversationId: string, options?: { onlyIfDraft?: boolean }) =>
    apiFetch<void>(
      `/api/conversations/${conversationId}${options?.onlyIfDraft ? '?only_if_draft=true' : ''}`,
      {
        method: 'DELETE',
      },
    ),
  messages: (conversationId: string): Promise<Message[]> =>
    apiFetch<MessagesEnvelope>(`/api/conversations/${conversationId}/messages`).then(
      (env) => env.messages,
    ),
  exportMessages: (conversationId: string) =>
    apiFetch<MessagesEnvelope>(`/api/conversations/${conversationId}/messages?view=export`, {
      cache: 'no-store',
    }),
  messagesEnvelope: (conversationId: string) =>
    apiFetch<MessagesEnvelope>(`/api/conversations/${conversationId}/messages`),
  files: (conversationId: string): Promise<FileItem[]> =>
    apiFetch<FileItem[]>(`/api/conversations/${conversationId}/files`),
  debugTraces: (conversationId: string) =>
    apiFetch<DebugTraceListResponse>(`/api/conversations/${conversationId}/debug/traces`),
  debugTraceDetail: (conversationId: string, traceId: string) =>
    apiFetch<DebugTraceDetailResponse>(
      `/api/conversations/${conversationId}/debug/traces/${traceId}`,
    ),
  switchBranch: (conversationId: string, checkpointId: string) =>
    apiFetch<void>(`/api/conversations/${conversationId}/messages/switch-branch`, {
      method: 'POST',
      body: JSON.stringify({ checkpoint_id: checkpointId }),
    }),
  followupSuggestion: (conversationId: string) =>
    apiFetch<{ suggestion: string | null }>(
      `/api/conversations/${conversationId}/followup-suggestion`,
      { method: 'POST' },
    ),
}
