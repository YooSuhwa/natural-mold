'use client'

import { useCallback, useSyncExternalStore } from 'react'
import {
  matchQuery,
  useQueryClient,
  type InfiniteData,
  type Query,
  type QueryClient,
  type QueryKey,
} from '@tanstack/react-query'
import { useConversationDetail, conversationKeys } from '@/lib/hooks/use-conversations'
import type {
  Conversation,
  ConversationListEnvelope,
  ConversationWithAgentListEnvelope,
} from '@/lib/types'

function findConversationTitle(
  conversations: readonly Conversation[] | undefined,
  conversationId: string,
): string | null {
  const found = conversations?.find((conversation) => conversation.id === conversationId)
  return found?.title ?? null
}

function findTitleInPages<T extends { items: readonly Conversation[] }>(
  pages: readonly [readonly unknown[], InfiniteData<T> | undefined][],
  conversationId: string,
): string | null {
  for (const [, data] of pages) {
    const title = findConversationTitle(
      data?.pages.flatMap((page) => page.items),
      conversationId,
    )
    if (title) return title
  }
  return null
}

/** The navigator owns separate caches for the detail, plain list and each paginated search. */
export function withholdConversationTitle(
  client: QueryClient,
  agentId: string,
  conversationId: string,
) {
  const cache = client.getQueryCache()
  const detail = { queryKey: conversationKeys.detail(conversationId), exact: true }
  const list = { queryKey: conversationKeys.list(agentId), exact: true }
  const agentPages = { queryKey: conversationKeys.agentPagesRoot(agentId) }
  const globalPages = { queryKey: conversationKeys.globalPagesRoot }
  const redact = (row: Conversation) =>
    row.id === conversationId && row.title !== null ? { ...row, title: null } : row

  function clearTitle(query: Query) {
    const key = query.queryKey
    if (matchQuery(detail, query)) {
      const row = client.getQueryData<Conversation>(key)
      if (row?.id === conversationId && row.title !== null) client.setQueryData(key, redact(row))
    } else if (matchQuery(list, query)) {
      const rows = client.getQueryData<Conversation[]>(key)
      if (findConversationTitle(rows, conversationId)) client.setQueryData(key, rows?.map(redact))
    } else if (matchQuery(agentPages, query) || matchQuery(globalPages, query)) {
      const data = client.getQueryData<InfiniteData<ConversationListEnvelope>>(key)
      if (data?.pages.some((page) => findConversationTitle(page.items, conversationId))) {
        client.setQueryData(key, {
          ...data,
          pages: data.pages.map((page) => ({ ...page, items: page.items.map(redact) })),
        })
      }
    }
  }

  // A navigator poll or an optimistic upsert can finish while the transcript is withheld.
  const unsubscribe = cache.subscribe((event) => {
    if (
      event.type === 'updated' &&
      (event.action.type === 'success' || event.action.type === 'setState')
    )
      clearTitle(event.query)
  })
  for (const filter of [detail, list, agentPages, globalPages])
    void client.cancelQueries<QueryKey>(filter)
  for (const query of cache.getAll()) clearTitle(query)
  return unsubscribe
}

function cachedNavigatorTitle(queryClient: QueryClient, agentId: string, conversationId: string) {
  const listTitle = findConversationTitle(
    queryClient.getQueryData<Conversation[]>(conversationKeys.list(agentId)),
    conversationId,
  )
  if (listTitle) return listTitle
  const pageTitle = findTitleInPages(
    queryClient.getQueriesData<InfiniteData<ConversationListEnvelope>>({
      queryKey: conversationKeys.agentPagesRoot(agentId),
    }),
    conversationId,
  )
  if (pageTitle) return pageTitle
  return findTitleInPages(
    queryClient.getQueriesData<InfiniteData<ConversationWithAgentListEnvelope>>({
      queryKey: conversationKeys.globalPagesRoot,
    }),
    conversationId,
  )
}

export function useConversationTitle(
  agentId: string,
  conversationId: string,
  fallbackAgentName?: string | null,
  options: { readonly detailEnabled?: boolean } = {},
): string | undefined {
  const queryClient = useQueryClient()
  const subscribe = useCallback(
    (notify: () => void) => {
      const agentList = { queryKey: conversationKeys.list(agentId) }
      const globalPages = { queryKey: conversationKeys.globalPagesRoot }
      return queryClient.getQueryCache().subscribe((event) => {
        if (
          event.type !== 'removed' &&
          !(
            event.type === 'updated' &&
            (event.action.type === 'success' || event.action.type === 'setState')
          )
        )
          return
        if (matchQuery(agentList, event.query) || matchQuery(globalPages, event.query)) notify()
      })
    },
    [queryClient, agentId],
  )
  const readTitle = useCallback(
    () => cachedNavigatorTitle(queryClient, agentId, conversationId),
    [queryClient, agentId, conversationId],
  )
  const cachedTitle = useSyncExternalStore(subscribe, readTitle, readTitle)
  const detail = useConversationDetail(
    conversationId,
    (options.detailEnabled ?? true) && !cachedTitle,
  )
  return cachedTitle ?? detail.data?.title ?? fallbackAgentName ?? undefined
}
