'use client'

import { useCallback, useMemo } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  publicMessageIdMap,
  resolveFeedbackMessageId,
  useChatFeedbackAdapter,
} from '@/lib/chat/feedback-adapter'
import { conversationKeys, useFetchMessagesEnvelope } from '@/lib/hooks/use-conversations'
import type { Message, MessagesEnvelope } from '@/lib/types'

export function useConversationFeedback(
  conversationId: string,
  messages: Message[],
  updateDisplay: (update: (value: MessagesEnvelope) => MessagesEnvelope) => void,
) {
  const queryClient = useQueryClient()
  const ratingByMessage = useMemo(() => {
    const map = new Map<string, 'up' | 'down'>()
    for (const m of messages) {
      if (m.feedback?.rating) map.set(m.id, m.feedback.rating)
    }
    return map
  }, [messages])
  const getActiveRating = useCallback((mid: string) => ratingByMessage.get(mid), [ratingByMessage])

  const fetchMessagesEnvelope = useFetchMessagesEnvelope()
  const publicMessageIds = useMemo(() => publicMessageIdMap(messages), [messages])
  const getFeedbackMessageId = useCallback(
    (id: string) => resolveFeedbackMessageId(publicMessageIds, id),
    [publicMessageIds],
  )
  const refreshFeedbackMessageId = useCallback(
    async (id: string) => {
      if (!conversationId) return undefined
      const envelope = await fetchMessagesEnvelope(conversationId)
      const publicId = resolveFeedbackMessageId(publicMessageIdMap(envelope.messages), id)
      if (!publicId) return undefined
      const rating = envelope.messages.find((message) => message.id === publicId)?.feedback?.rating
      return { id: publicId, rating }
    },
    [fetchMessagesEnvelope, conversationId],
  )
  return useChatFeedbackAdapter(conversationId, getActiveRating, {
    resolveMessageId: getFeedbackMessageId,
    refreshMessageId: refreshFeedbackMessageId,
    onMutate: (messageId, rating) => {
      updateDisplay((previous) => ({
        ...previous,
        messages: previous.messages.map((message) =>
          message.id === messageId ? { ...message, feedback: rating ? { rating } : null } : message,
        ),
      }))
      queryClient.invalidateQueries({
        queryKey: conversationKeys.messages(conversationId),
      })
    },
  })
}
