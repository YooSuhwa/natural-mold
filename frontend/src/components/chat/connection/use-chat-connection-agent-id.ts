'use client'

import { useParams } from 'next/navigation'

import { useHiTL } from '@/lib/chat/hitl-context'

/** The agent whose readiness a connection card in the transcript reads. */
export function useChatConnectionAgentId(): string | undefined {
  const hitl = useHiTL()
  const routeAgentId = useParams<{ agentId?: string }>()?.agentId
  return hitl?.agentId || routeAgentId || undefined
}
