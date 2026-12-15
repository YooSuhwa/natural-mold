'use client'

import { useQuery } from '@tanstack/react-query'
import { conversationsApi } from '@/lib/api/conversations'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import { retryFileList, useConversationFileDenial } from './use-conversation-file-access'

export function useConversationFiles(conversationId: string | null | undefined) {
  const denied = useConversationFileDenial(conversationId)
  const query = useQuery({
    queryKey: conversationKeys.files(conversationId),
    queryFn: () => conversationsApi.files(conversationId ?? ''),
    enabled: Boolean(conversationId),
    retry: retryFileList,
    staleTime: 15_000,
  })
  return denied ? { ...query, data: undefined } : query
}
