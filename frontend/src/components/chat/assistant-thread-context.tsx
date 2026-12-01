'use client'

import { createContext, useContext } from 'react'
import type { User } from '@/lib/types/user'
import type { DeepAgentsStateSnapshot } from '@/lib/chat/deepagents-state'
import type { RunActivity } from '@/lib/chat/activity-types'

export interface AssistantThreadDynamicContextValue {
  readonly activities: readonly RunActivity[]
  readonly agentImagePublicAsset: boolean
  readonly agentImageUrl?: string | null
  readonly agentName?: string
  readonly builderAgentSubtitle?: string
  readonly deepAgentsState?: DeepAgentsStateSnapshot
  readonly readOnlyConversation?: boolean
  readonly enableBranchActions?: boolean
  readonly isBuilder: boolean
  readonly showMessageTimestamp: boolean
  readonly user?: User | null
}

export const AssistantThreadDynamicContext =
  createContext<AssistantThreadDynamicContextValue | null>(null)

export function useAssistantThreadDynamicContext(): AssistantThreadDynamicContextValue {
  const value = useContext(AssistantThreadDynamicContext)
  if (!value) {
    throw new Error('AssistantThreadDynamicContext is missing')
  }
  return value
}
