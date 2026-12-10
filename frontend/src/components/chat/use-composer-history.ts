'use client'

import { useCallback, useContext, useEffect, useMemo, useRef, type KeyboardEvent } from 'react'
import { useAui, useAuiState } from '@assistant-ui/react'
import {
  caretOnFirstLine,
  caretOnLastLine,
  collectUserHistory,
  historyItemAt,
  stepHistoryIndex,
} from '@/lib/chat/composer-history'
import { AgUiChatActionContext } from '@/lib/ag-ui/chat-action-context'
import {
  AgUiInboxMessageContext,
  mayDisplayUserInput,
  wireChatMessageId,
} from '@/lib/ag-ui/chat-message-identity'
import { focusTextareaAtEnd } from './composer-focus'

const HISTORY_SEP = '\u0000'

export function useComposerHistory(conversationId: string | null): {
  handleHistoryKeyDown: (event: KeyboardEvent<HTMLTextAreaElement>) => void
} {
  const aui = useAui()
  const liveInboxIds = useContext(AgUiInboxMessageContext)
  const policyVersion = useContext(AgUiChatActionContext)?.outputPolicyVersion
  const historySig = useAuiState((state) =>
    collectUserHistory(
      (policyVersion !== undefined || liveInboxIds.size) && Array.isArray(state.thread.messages)
        ? state.thread.messages.filter(
            (message) =>
              mayDisplayUserInput(message, policyVersion) &&
              !liveInboxIds.has(wireChatMessageId(message)),
          )
        : state.thread.messages,
    ).join(HISTORY_SEP),
  )
  const history = useMemo(() => (historySig ? historySig.split(HISTORY_SEP) : []), [historySig])
  const composerText = useAuiState((state) => (state.composer.isEditing ? state.composer.text : ''))

  const indexRef = useRef(-1)
  const draftRef = useRef('')
  const lastAppliedRef = useRef<string | null>(null)

  useEffect(() => {
    indexRef.current = -1
    draftRef.current = ''
    lastAppliedRef.current = null
  }, [conversationId, policyVersion])

  useEffect(() => {
    if (lastAppliedRef.current !== null && composerText !== lastAppliedRef.current) {
      indexRef.current = -1
      lastAppliedRef.current = null
    }
  }, [composerText])

  const applyText = useCallback(
    (textarea: HTMLTextAreaElement, next: string) => {
      lastAppliedRef.current = next
      aui.composer.setText(next)
      requestAnimationFrame(() => focusTextareaAtEnd(textarea))
    },
    [aui],
  )

  const handleHistoryKeyDown = useCallback(
    (event: KeyboardEvent<HTMLTextAreaElement>) => {
      if (event.defaultPrevented) return
      if (event.nativeEvent.isComposing) return
      if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
      if (event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return
      if (history.length === 0) return

      const textarea = event.currentTarget
      const direction = event.key === 'ArrowUp' ? 'up' : 'down'
      if (direction === 'up' && !caretOnFirstLine(textarea.value, textarea.selectionStart)) return
      if (direction === 'down' && !caretOnLastLine(textarea.value, textarea.selectionEnd)) return

      const nextIndex = stepHistoryIndex(history.length, indexRef.current, direction)
      if (nextIndex === null) return

      event.preventDefault()
      if (indexRef.current === -1) {
        draftRef.current = textarea.value
      }
      indexRef.current = nextIndex
      const item = historyItemAt(history, nextIndex)
      applyText(textarea, item ?? draftRef.current)
    },
    [applyText, history],
  )

  return { handleHistoryKeyDown }
}
