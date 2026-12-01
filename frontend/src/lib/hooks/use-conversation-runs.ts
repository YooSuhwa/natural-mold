'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { conversationRunsApi } from '@/lib/api/conversation-runs'
import { isActiveRunStatus } from '@/lib/chat-runs/status'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { conversationKeys } from './use-conversations'

export const conversationRunKeys = {
  partialOutput: (conversationId: string, runId: string) =>
    ['conversations', conversationId, 'runs', runId, 'partial-output'] as const,
  active: (conversationId: string) => ['conversations', conversationId, 'runs', 'active'] as const,
  detail: (conversationId: string, runId: string) =>
    ['conversations', conversationId, 'runs', runId] as const,
}

export function useActiveConversationRun(conversationId: string, enabled = true) {
  return useQuery({
    queryKey: conversationRunKeys.active(conversationId),
    queryFn: () => conversationRunsApi.active(conversationId),
    enabled: enabled && !!conversationId,
    refetchInterval: (query) =>
      query.state.data && isActiveRunStatus(query.state.data.status) ? 1000 : false,
    refetchOnWindowFocus: false,
  })
}

export function useConversationRun(
  conversationId: string,
  runId: string | null,
  enabled = true,
  options?: { staleTime: number },
) {
  return useQuery({
    queryKey: conversationRunKeys.detail(conversationId, runId ?? 'none'),
    queryFn: () => conversationRunsApi.get(conversationId, runId ?? ''),
    enabled: enabled && !!conversationId && !!runId,
    // The message link can be read before the worker commits its terminal status and metrics.
    refetchInterval: ({ state }) =>
      state.status === 'success' && isActiveRunStatus(state.data?.status) ? 1000 : false,
    refetchOnWindowFocus: false,
    ...options,
  })
}

export function useCancelConversationRun(conversationId: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (input: string | { runId: string; cascade: true }) =>
      typeof input === 'string'
        ? conversationRunsApi.cancel(conversationId, input)
        : conversationRunsApi.cancel(conversationId, input.runId, input.cascade),
    onSuccess: (run, input) => {
      const runId = typeof input === 'string' ? input : input.runId
      queryClient.invalidateQueries({ queryKey: conversationKeys.messages(conversationId) })
      queryClient.invalidateQueries({ queryKey: conversationRunKeys.active(conversationId) })
      queryClient.invalidateQueries({ queryKey: conversationRunKeys.detail(conversationId, runId) })
      queryClient.invalidateQueries({ queryKey: agentQueryKeys.all })
      if (run.agent_id) {
        queryClient.invalidateQueries({ queryKey: conversationKeys.list(run.agent_id) })
      }
    },
  })
}
