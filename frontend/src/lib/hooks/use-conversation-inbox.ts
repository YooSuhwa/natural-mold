'use client'

import { useQuery } from '@tanstack/react-query'

import { conversationInboxApi, type ConversationInboxItem } from '@/lib/api/conversation-inbox'
import {
  conversationRunSteersApi,
  RUN_STEER_PAGE_SIZE,
  type RunSteerReceipt,
} from '@/lib/api/conversation-run-steers'
import { isAgentInboxSource } from '@/lib/chat/inbox-message'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { useMySettings } from './use-feature-settings'

const WAITING_MS = 1500
const WATCHING_MS = 10_000

/** What an agent sent that the working run has not taken yet (queued inputs are the queue's). */
function agentSteers(items: ConversationInboxItem[]): ConversationInboxItem[] {
  return items.filter((item) => item.kind === 'steer' && isAgentInboxSource(item.source))
}

function mayHaveOutstandingAgentSteers(rows: RunSteerReceipt[]): boolean {
  // The existing history may have older pages. Never hide a held instruction on rollback.
  return (
    rows.length >= RUN_STEER_PAGE_SIZE ||
    rows.some(
      (row) =>
        isAgentInboxSource(row.source) && ['pending', 'held', 'needs_review'].includes(row.status),
    )
  )
}

/**
 * Agent-sent input on its way to the conversation's run. `watching` is true while a run
 * works or waits for an approval: that is when an agent's input can arrive unannounced.
 */
export function useAgentInboxSteers(conversationId: string | null | undefined, watching: boolean) {
  const accepting = useMySettings().data?.inbox_agent_sources_enabled === true
  const history = useQuery({
    queryKey: conversationQueryKeys.steers(conversationId ?? ''),
    queryFn: ({ signal }) => conversationRunSteersApi.list(conversationId ?? '', signal),
    enabled: false, // Observe the history already loaded by the composer.
    select: mayHaveOutstandingAgentSteers,
  })
  const enabled = Boolean(conversationId) && (accepting || history.data === true)
  const query = useQuery({
    queryKey: conversationQueryKeys.inbox(conversationId ?? ''),
    queryFn: ({ signal }) => conversationInboxApi.list(conversationId ?? '', signal),
    enabled,
    select: agentSteers,
    refetchInterval: (state) =>
      agentSteers(state.state.data ?? []).length > 0
        ? WAITING_MS
        : accepting && watching
          ? WATCHING_MS
          : false,
    refetchOnWindowFocus: true,
    retry: false,
  })
  return enabled ? query.data : undefined
}
