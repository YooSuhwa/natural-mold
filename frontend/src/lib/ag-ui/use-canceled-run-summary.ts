'use client'

import { buildPersistedRunSummary } from '@/lib/chat/run-summary-model'
import { useConversationRun } from '@/lib/hooks/use-conversation-runs'
import type { ConversationRun } from '@/lib/types'
import type { AgUiChatSessionState } from './chat-history'

export function useCanceledRunSummary(
  conversationId: string,
  state: AgUiChatSessionState,
  latest: ConversationRun | null,
) {
  const id = state.activeRunId || state.readDenied ? null : state.lastTerminalPhysicalRunId
  const declared =
    (latest?.id === id &&
      latest?.conversation_id === conversationId &&
      latest.status === 'canceled') ||
    state.nativeActivities.some(
      (item) => item.runId === id && item.terminalRunStatus === 'canceled',
    )
  const detail = useConversationRun(conversationId, id, !!id && declared, { staleTime: 0 })
  if (!id || !declared || detail.isError) return null
  const run = detail.data
  if (
    !run ||
    run.id !== id ||
    run.conversation_id !== conversationId ||
    run.status !== 'canceled'
  ) {
    return null
  }
  return buildPersistedRunSummary(
    run.id,
    run.status,
    run.metrics,
    run.error_code,
    run.refusal_retried,
    run.model_name,
  )
}
