'use client'

import { useLayoutEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSetAtom } from 'jotai'
import { artifactKeys, listConversationArtifacts } from '@/lib/api/artifacts'
import { setConversationArtifactsAtom } from '@/lib/stores/chat-artifacts'

export function useConversationArtifacts(conversationId: string | null | undefined) {
  const setConversationArtifacts = useSetAtom(setConversationArtifactsAtom)
  const query = useQuery({
    queryKey: artifactKeys.conversation(conversationId),
    queryFn: () => listConversationArtifacts(conversationId ?? ''),
    enabled: Boolean(conversationId),
    staleTime: 15_000,
  })

  const data = query.isError ? undefined : query.data
  useLayoutEffect(() => {
    if (conversationId && (query.isError || data)) {
      setConversationArtifacts({ conversationId, items: data ?? [] })
    }
  }, [conversationId, data, query.isError, setConversationArtifacts])

  return query.isError ? { ...query, data: undefined } : query
}
