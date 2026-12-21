'use client'

import { createContext, useContext } from 'react'

export const DraftConversationId = createContext<string | null>(null)
export const ToolApprovalAgent = createContext<string | null>(null)
export const AgentSettingsTarget = createContext<string | null>(null)
export const ChatConversationContext = createContext<string | null>(null)

export const ChatWorkCommandConversationContext = createContext<string | null>(null)

export function useChatConversationId(): string | null {
  return useContext(ChatConversationContext)
}
