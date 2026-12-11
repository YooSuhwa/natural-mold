'use client'

import type { ConnectionRequirement } from '@/lib/chat/connection-requirement'

import { ConnectionRequiredCard } from './connection-required-card'
import { useChatConnectionAgentId } from './use-chat-connection-agent-id'

/**
 * The card under an answer that left out optional tools whose connection was missing
 * (spec 1-1): one card lists every item. Connecting never re-runs the answer.
 */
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
