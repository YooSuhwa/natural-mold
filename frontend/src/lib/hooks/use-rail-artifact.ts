import { useIsFetching, useQueryClient } from '@tanstack/react-query'
import { useAtomValue } from 'jotai'
import { artifactKeys } from '@/lib/api/artifacts'
import { chatArtifactsAtom } from '@/lib/stores/chat-artifacts'
import type { ArtifactsPayload } from '@/lib/stores/chat-right-rail'
import type { ArtifactSummary } from '@/lib/types'
import { useConversationFileDenial } from './use-conversation-file-access'

export function useRailArtifact(payload?: ArtifactsPayload) {
  const conversations = useAtomValue(chatArtifactsAtom)
  const queryKey = artifactKeys.conversation(payload?.conversationId)
  const client = useQueryClient()
  const fetching = useIsFetching({ queryKey, exact: true })
  const denied = useConversationFileDenial(payload?.conversationId)
  if (!payload || denied) return null
  const state = conversations[payload.conversationId]
  const items = state?.items ?? []
  const id = payload.selectedArtifactId
  if (id) {
    const selected = items.find((item) => item.id === id)
    if (selected) return selected
    const latest = client.getQueryState<ArtifactSummary[]>(queryKey)
    if (fetching || (latest?.status === 'success' && latest.data?.some((row) => row.id === id))) {
      return null
    }
  }
  return items.find((item) => item.id === state?.selectedArtifactId) ?? items[0] ?? null
}
