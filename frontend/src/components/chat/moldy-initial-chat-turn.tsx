'use client'

import { useEffect, useRef } from 'react'
import { useAui, useAuiState } from '@assistant-ui/react'

export function MoldyInitialChatTurn({
  text,
  request,
}: {
  readonly text: string
  readonly request: 'initialAgentBuilderRequest' | 'initialAssistantRequest'
}) {
  const aui = useAui()
  const ready = useAuiState((state) => state.thread.isEmpty && !state.thread.isRunning)
  const sent = useRef(false)
  useEffect(() => {
    if (!ready || sent.current) return
    sent.current = true
    aui.thread.append({
      content: [{ type: 'text', text }],
      runConfig: { custom: { [request]: true } },
    })
  }, [aui, ready, request, text])
  return null
}
