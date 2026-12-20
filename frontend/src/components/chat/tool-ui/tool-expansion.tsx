'use client'

import { createContext, type ReactNode, useContext, useMemo, useState } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { wireChatMessageId } from '@/lib/ag-ui/chat-message-identity'

const ToolMessageId = createContext<string | null>(null)
const Expansion = createContext<{
  readonly choices: ReadonlyMap<string, boolean>
  remember: (key: string, expanded: boolean) => void
} | null>(null)

export function ToolExpansionScope({ children }: { children: ReactNode }) {
  const [choices, setChoices] = useState<ReadonlyMap<string, boolean>>(() => new Map())
  const value = useMemo(
    () => ({
      choices,
      remember(key: string, expanded: boolean) {
        setChoices((previous) => new Map(previous).set(key, expanded))
      },
    }),
    [choices],
  )
  return <Expansion value={value}>{children}</Expansion>
}

export function ToolMessageScope({ children }: { children: ReactNode }) {
  const id = useAuiState((s) => (s.message ? wireChatMessageId(s.message) : null))
  return <ToolMessageId value={id}>{children}</ToolMessageId>
}

export function useToolExpansion(
  kind: 'group' | 'call',
  toolCallId: string | undefined,
  defaultExpanded = false,
) {
  const messageId = useContext(ToolMessageId)
  const expansion = useContext(Expansion)
  if (!expansion || !messageId || !toolCallId) return { defaultExpanded }
  const key = JSON.stringify([messageId, kind, toolCallId])
  return {
    defaultExpanded: expansion.choices.get(key) ?? defaultExpanded,
    onExpandedChange: (open: boolean) => expansion.remember(key, open),
  }
}
