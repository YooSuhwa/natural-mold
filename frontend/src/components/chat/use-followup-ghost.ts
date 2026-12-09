'use client'

import { useCallback, type KeyboardEvent, type RefObject } from 'react'
import { useAtomValue, useSetAtom } from 'jotai'
import { useAui, useAuiState } from '@assistant-ui/react'
import {
  chatFollowupSuggestionAtom,
  followupEnabledAtom,
  setConversationFollowupAtom,
} from '@/lib/stores/chat-followup'
import { focusTextareaAtEnd } from './composer-focus'

export function useFollowupGhost(
  conversationId: string | null,
  textareaRef: RefObject<HTMLTextAreaElement | null>,
): {
  ghostText: string | null
  handleGhostKeyDown: (event: KeyboardEvent<HTMLTextAreaElement>) => void
  acceptGhost: () => void
} {
  const aui = useAui()
  const enabled = useAtomValue(followupEnabledAtom)
  const suggestions = useAtomValue(chatFollowupSuggestionAtom)
  const setFollowup = useSetAtom(setConversationFollowupAtom)
  const composerEmpty = useAuiState(
    (state) => !state.composer.isEditing || state.composer.text.trim() === '',
  )
  const isRunning = useAuiState((state) => state.thread.isRunning)

  const suggestion = conversationId ? (suggestions[conversationId] ?? null) : null
  const ghostText = enabled && composerEmpty && !isRunning ? suggestion : null

  const acceptGhost = useCallback(() => {
    if (!ghostText || !conversationId) return
    aui.composer.setText(ghostText)
    setFollowup({ conversationId, suggestion: null })
    requestAnimationFrame(() => focusTextareaAtEnd(textareaRef.current))
  }, [aui, conversationId, ghostText, setFollowup, textareaRef])

  const handleGhostKeyDown = useCallback(
    (event: KeyboardEvent<HTMLTextAreaElement>) => {
      if (event.defaultPrevented) return
      if (event.nativeEvent.isComposing) return
      if (!ghostText || !conversationId) return
      if (event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return

      if (event.key === 'ArrowRight' || event.key === 'End') {
        event.preventDefault()
        acceptGhost()
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setFollowup({ conversationId, suggestion: null })
      }
    },
    [acceptGhost, conversationId, ghostText, setFollowup],
  )

  return { ghostText, handleGhostKeyDown, acceptGhost }
}
