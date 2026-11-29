'use client'

import { useQuery } from '@tanstack/react-query'

import { conversationInboxApi, type ConversationInboxItem } from '@/lib/api/conversation-inbox'
import { isAgentInboxSource } from '@/lib/chat/inbox-message'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'

const WAITING_MS = 1500
const WATCHING_MS = 10_000

/** What an agent sent that the working run has not taken yet (queued inputs are the queue's). */
function agentSteers(items: ConversationInboxItem[]): ConversationInboxItem[] {
  return items.filter((item) => item.kind === 'steer' && isAgentInboxSource(item.source))
}

/**
 * Agent-sent input on its way to the conversation's run. `watching` is true while a run
 * works or waits for an approval: that is when an agent's input can arrive unannounced.
 */
export function useAgentInboxSteers(conversationId: string | null | undefined, watching: boolean) {
  const query = useQuery({
    queryKey: conversationQueryKeys.inbox(conversationId ?? ''),
    queryFn: ({ signal }) => conversationInboxApi.list(conversationId ?? '', signal),
    enabled: Boolean(conversationId),
    select: agentSteers,
    refetchInterval: (state) =>
      agentSteers(state.state.data ?? []).length > 0 ? WAITING_MS : watching ? WATCHING_MS : false,
    refetchOnWindowFocus: true,
    retry: false,
  })
  return query.data
}
