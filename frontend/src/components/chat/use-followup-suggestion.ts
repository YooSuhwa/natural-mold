'use client'

import { useContext, useEffect, useRef } from 'react'
import { useAtomValue, useSetAtom } from 'jotai'
import { useAuiState } from '@assistant-ui/react'
import { AgUiFollowupCompletionContext } from '@/lib/ag-ui/followup-completion-context'
import { useFollowupSuggestionMutation } from '@/lib/hooks/use-conversations'
import { followupEnabledAtom, setConversationFollowupAtom } from '@/lib/stores/chat-followup'
import { reportClientError } from '@/lib/logging/client-logger'

export function useFollowupSuggestion(conversationId: string | null): void {
  const enabled = useAtomValue(followupEnabledAtom)
  const setFollowup = useSetAtom(setConversationFollowupAtom)
  const isRunning = useAuiState((s) => s.thread.isRunning)
  const localSuccess = useContext(AgUiFollowupCompletionContext)
  const consumedSuccess = useRef(localSuccess)
  const previousConversation = useRef(conversationId)
  const prevRunning = useRef(isRunning)
  const { mutateAsync: fetchSuggestion } = useFollowupSuggestionMutation()

  useEffect(() => {
    const wasRunning = prevRunning.current
    prevRunning.current = isRunning
    if (conversationId !== previousConversation.current) {
      previousConversation.current = conversationId
      consumedSuccess.current = localSuccess
      return
    }
    if (!conversationId) return

    if (!wasRunning && isRunning) {
      setFollowup({ conversationId, suggestion: null })
      return
    }

    if (isRunning) return
    const justCompleted =
      localSuccess === undefined
        ? wasRunning
        : Boolean(localSuccess && localSuccess !== consumedSuccess.current)
    consumedSuccess.current = localSuccess
    if (!justCompleted || !enabled) return

    let cancelled = false
    const handlePageHide = () => {
      cancelled = true
    }
    window.addEventListener('pagehide', handlePageHide, { once: true })
    fetchSuggestion(conversationId)
      .then((response) => {
        if (cancelled) return
        setFollowup({ conversationId, suggestion: response.suggestion ?? null })
      })
      .catch((error) => {
        if (cancelled) return
        reportClientError('useFollowupSuggestion', 'suggestion fetch failed:', error)
      })
    return () => {
      cancelled = true
      window.removeEventListener('pagehide', handlePageHide)
    }
  }, [conversationId, enabled, fetchSuggestion, isRunning, localSuccess, setFollowup])
}
