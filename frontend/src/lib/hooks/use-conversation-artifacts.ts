'use client'

import { useLayoutEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSetAtom } from 'jotai'
import { artifactKeys, listConversationArtifacts } from '@/lib/api/artifacts'
import { setConversationArtifactsAtom } from '@/lib/stores/chat-artifacts'
import { retryFileList, useConversationFileDenial } from './use-conversation-file-access'

export function useConversationArtifacts(conversationId: string | null | undefined) {
  const setConversationArtifacts = useSetAtom(setConversationArtifactsAtom)
  const denied = useConversationFileDenial(conversationId)
  const query = useQuery({
    queryKey: artifactKeys.conversation(conversationId),
    queryFn: () => listConversationArtifacts(conversationId ?? ''),
    enabled: Boolean(conversationId),
    retry: retryFileList,
    staleTime: 15_000,
  })

  const unavailable = query.isError || !!denied
  const data = unavailable ? undefined : query.data
  useLayoutEffect(() => {
    if (conversationId && (unavailable || data)) {
      setConversationArtifacts({ conversationId, items: data ?? [] })
    }
  }, [conversationId, data, unavailable, setConversationArtifacts])

  return unavailable ? { ...query, data: undefined } : query
}
