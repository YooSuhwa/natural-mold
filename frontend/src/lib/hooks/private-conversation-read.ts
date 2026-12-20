import type { QueryClient, QueryKey } from '@tanstack/react-query'
import { hashKey } from '@tanstack/react-query'
import { conversationAccessDenied } from '@/lib/chat-runs/conversation-access'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { runSubscribedQuery } from './run-subscribed-query'

export function clearRefusedReads(
  client: QueryClient,
  id: string,
  error: unknown,
  current?: QueryKey,
) {
  if (!conversationGateFailureFromError(error) && !conversationAccessDenied(error)) return
  for (const queryKey of [conversationQueryKeys.steers(id), conversationQueryKeys.inbox(id)]) {
    void client.cancelQueries({
      queryKey,
      predicate: (query) => !current || query.queryHash !== hashKey(current),
    })
    client.setQueriesData({ queryKey }, [], { updatedAt: 1 })
  }
}

export async function readPrivatePage<T>(
  client: QueryClient,
  id: string,
  key: QueryKey,
  signal: AbortSignal,
  read: () => Promise<T>,
) {
  try {
    return await runSubscribedQuery(signal, read)
  } catch (error) {
    if (!signal.aborted) clearRefusedReads(client, id, error, key)
    throw error
  }
}
