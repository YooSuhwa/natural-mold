'use client'

import { useMemo } from 'react'
import { useLocalRuntime, type ChatModelAdapter } from '@assistant-ui/react'

export function useDraftChatRuntime(
  onFirstMessage: (text: string, signal: AbortSignal) => Promise<void>,
) {
  const adapter = useMemo<ChatModelAdapter>(
    () => ({
      async run({ messages, abortSignal }) {
        const text = messages
          .at(-1)
          ?.content.flatMap((part) => (part.type === 'text' ? [part.text] : []))
          .join('')
          .trim()
        if (text) await onFirstMessage(text, abortSignal)
        return { content: [] }
      },
    }),
    [onFirstMessage],
  )
  return useLocalRuntime(adapter)
}
