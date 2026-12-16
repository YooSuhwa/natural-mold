'use client'

import { useMutation, useQuery } from '@tanstack/react-query'
import { testRequestId } from '@/lib/agents/private-chat-session-storage'
import { bindAssistantConversation, type AssistantPanelKind } from '@/lib/api/assistant'
import { ApiError } from '@/lib/api/errors'
import { builderApi } from '@/lib/api/builder'
import { conversationsApi } from '@/lib/api/conversations'
import { privateChatQueryKeys } from '@/lib/query-keys/private-chat'
import { runSubscribedQuery } from './run-subscribed-query'

export type { AssistantConversation, AssistantPanelKind } from '@/lib/api/assistant'

export function useAssistantChatBinding(
  ownerOrgId: string | undefined,
  userId: string | undefined,
  agentId: string,
  panel: AssistantPanelKind,
  active: boolean,
) {
  return useQuery({
    queryKey: privateChatQueryKeys.assistant(ownerOrgId, userId, agentId, panel),
    enabled: !!ownerOrgId && !!userId && active,
    queryFn: ({ signal }) =>
      runSubscribedQuery(signal, () => bindAssistantConversation(agentId, panel, signal)),
  })
}

export function useSettingsTestChat(
  generation: number,
  agentId: string,
  version: string | undefined,
  requestId: string,
  active: boolean,
) {
  return useQuery({
    queryKey: privateChatQueryKeys.test(generation, agentId, version),
    queryFn: ({ signal }) =>
      conversationsApi.createSettingsTest(
        agentId,
        testRequestId(`moldy:settings-test:${agentId}:${version ?? ''}`, requestId),
        signal,
      ),
    enabled: active,
    staleTime: Infinity,
  })
}

export function useBuilderChatBinding(ownerKey: string, sessionId?: string, alreadyBound?: string) {
  return useQuery({
    queryKey: privateChatQueryKeys.builder(ownerKey, sessionId),
    queryFn: ({ signal }) => builderApi.bindConversation(sessionId ?? '', signal),
    enabled: !!sessionId && alreadyBound !== sessionId,
    staleTime: Infinity,
    retry: false,
  })
}

export function useStartBuilderChat() {
  return useMutation({
    mutationFn: async ({
      id,
      text,
      signal,
    }: {
      id: string
      text: string
      signal?: AbortSignal
    }) => {
      const session = await builderApi.start(text, id, signal)
      return builderApi.bindConversation(session.id, signal)
    },
  })
}

export function useBuilderStatus(ownerKey: string, sessionId?: string) {
  return useQuery({
    queryKey: privateChatQueryKeys.builderStatus(ownerKey, sessionId),
    enabled: !!sessionId,
    queryFn: ({ signal }) => builderApi.getSession(sessionId ?? '', signal),
    retry: (count, error) =>
      count < 2 && (!(error instanceof ApiError) || error.status === 429 || error.status >= 500),
  })
}
