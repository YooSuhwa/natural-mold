'use client'

import { useCallback, useState } from 'react'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import type { MessagesEnvelope } from '@/lib/types'

export function useChatHistoryDisplay(conversationId: string | null) {
  const generation = currentOrgScope().generation
  const [result, setResult] = useState<{
    conversationId: string
    generation: number
    display: MessagesEnvelope | null | undefined
  }>()
  const onHistoryDisplay = useCallback(
    (id: string, display: MessagesEnvelope | null | undefined) => {
      if (id !== conversationId || !isOrgScopeCurrent({ generation })) return
      setResult((previous) =>
        previous?.conversationId === id &&
        previous.generation === generation &&
        previous.display === display
          ? previous
          : { conversationId: id, generation, display },
      )
    },
    [conversationId, generation],
  )
  const display =
    result?.conversationId === conversationId && result.generation === generation
      ? result.display
      : undefined

  const updateDisplay = useCallback(
    (update: (value: MessagesEnvelope) => MessagesEnvelope) => {
      if (!isOrgScopeCurrent({ generation })) return
      setResult((previous) =>
        previous?.conversationId === conversationId &&
        previous.generation === generation &&
        previous.display
          ? { ...previous, display: update(previous.display) }
          : previous,
      )
    },
    [conversationId, generation],
  )
  return { display, onHistoryDisplay, updateDisplay }
}
