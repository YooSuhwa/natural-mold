'use client'

import type { ReactNode } from 'react'
import { ConnectionRequiredCard } from '@/components/chat/connection/connection-required-card'
import { useChatConnectionAgentId } from '@/components/chat/connection/use-chat-connection-agent-id'
import {
  connectionRequirementKey,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'

const refusals = new WeakMap<readonly ConnectionRequirement[], number>()
let lastRefusal = 0

function refusalOf(requirements: readonly ConnectionRequirement[]): number {
  let id = refusals.get(requirements)
  if (id === undefined) {
    lastRefusal += 1
    id = lastRefusal
    refusals.set(requirements, id)
  }
  return id
}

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
        refusal={refusalOf(requirements)}
        requirements={requirements}
        surface="noContinue"
        agentId={agentId}
      />
    </>
  )
}
