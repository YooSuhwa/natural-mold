'use client'

import type { ReactNode } from 'react'
import { ConnectionRequiredCard } from '@/components/chat/connection/connection-required-card'
import { useChatConnectionAgentId } from '@/components/chat/connection/use-chat-connection-agent-id'
import {
  connectionRequirementKey,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'

export function McpAppConnectionFallback({
  requirements,
  children,
}: {
  readonly requirements: readonly ConnectionRequirement[]
  readonly children: ReactNode
}) {
  const agentId = useChatConnectionAgentId()
  if (requirements.length === 0) return children
  return (
    <>
      {children}
      <ConnectionRequiredCard
        key={requirements.map(connectionRequirementKey).join('|')}
        requirements={requirements}
        surface="noContinue"
        agentId={agentId}
      />
    </>
  )
}
