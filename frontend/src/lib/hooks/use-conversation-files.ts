'use client'

import { useQuery } from '@tanstack/react-query'
import { conversationsApi } from '@/lib/api/conversations'
import { conversationKeys } from '@/lib/hooks/use-conversations'

export function useConversationFiles(conversationId: string | null | undefined) {
  return useQuery({
    queryKey: conversationKeys.files(conversationId),
    queryFn: () => conversationsApi.files(conversationId ?? ''),
    enabled: Boolean(conversationId),
    staleTime: 15_000,
  })
}
