'use client'

import type { ConnectionRequirement } from '@/lib/chat/connection-requirement'

import { ConnectionRequiredCard } from './connection-required-card'
import { useChatConnectionAgentId } from './use-chat-connection-agent-id'

export function SkippedConnectionCard({
  requirements,
}: {
  readonly requirements: readonly ConnectionRequirement[]
}) {
  const agentId = useChatConnectionAgentId()
  return (
    <ConnectionRequiredCard
      requirements={requirements}
      surface="skipped"
      agentId={agentId}
      className="mt-3"
    />
  )
}
