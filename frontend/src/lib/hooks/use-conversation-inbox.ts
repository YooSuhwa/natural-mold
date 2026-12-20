'use client'

import { useQuery, useQueryClient } from '@tanstack/react-query'

import { conversationInboxApi, type ConversationInboxItem } from '@/lib/api/conversation-inbox'
import {
  conversationRunSteersApi,
  RUN_STEER_PAGE_SIZE,
  type RunSteerReceipt,
} from '@/lib/api/conversation-run-steers'
import { isAgentInboxSource } from '@/lib/chat/inbox-message'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { readPrivatePage } from './private-conversation-read'
import { useAgentInboxAccepting } from './use-feature-settings'

const WAITING_MS = 1500
const WATCHING_MS = 10_000

function agentSteers(items: ConversationInboxItem[]): ConversationInboxItem[] {
  return items.filter((item) => item.kind === 'steer' && isAgentInboxSource(item.source))
}

function mayHaveOutstandingAgentSteers(rows: RunSteerReceipt[]): boolean {
  return (
    rows.length >= RUN_STEER_PAGE_SIZE ||
    rows.some(
      (row) =>
        isAgentInboxSource(row.source) && ['pending', 'held', 'needs_review'].includes(row.status),
    )
  )
}

export function useAgentInboxSteers(conversationId: string | null | undefined, watching: boolean) {
  const client = useQueryClient()
  const accepting = useAgentInboxAccepting()
  const history = useQuery({
    queryKey: conversationQueryKeys.steers(conversationId ?? ''),
    queryFn: ({ signal, queryKey }) =>
      readPrivatePage(client, conversationId ?? '', queryKey, signal, () =>
        conversationRunSteersApi.list(conversationId ?? '', signal),
      ),
    enabled: false,
    select: mayHaveOutstandingAgentSteers,
  })
  const enabled = Boolean(conversationId) && (accepting || history.data === true)
  const query = useQuery({
    queryKey: conversationQueryKeys.inbox(conversationId ?? ''),
    queryFn: ({ signal, queryKey }) =>
      readPrivatePage(client, conversationId ?? '', queryKey, signal, () =>
        conversationInboxApi.list(conversationId ?? '', signal),
      ),
    enabled,
    staleTime: 0,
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
