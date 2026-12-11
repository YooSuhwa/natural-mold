'use client'

import { useCallback } from 'react'

import {
  connectionDefinitionKey,
  connectionReadinessVerdict,
  type ConnectionReadinessVerdict,
  type ConnectionRequirement,
  type ConnectionSurface,
} from '@/lib/chat/connection-requirement'
import { useAgentReadiness } from '@/lib/hooks/use-readiness'

/**
 * Re-reads the agent's readiness (shared `readinessQueryKeys.detail` cache) and decides
 * whether the items are connected (decision 3: kind and resource id, never the name). A
 * failed read leaves every id item unverifiable and the verdict says `read: 'failed'`, so the
 * card shows checkUnavailable instead of re-running. The query stays disabled: it is read only
 * when the card checks.
 */
export function useConnectionReadinessCheck(agentId: string | null | undefined) {
  const { data, refetch } = useAgentReadiness(agentId, false)
  const check = useCallback(
    async (
      requirements: readonly ConnectionRequirement[],
      options: { readonly surface: ConnectionSurface; readonly completed?: ReadonlySet<number> },
    ): Promise<ConnectionReadinessVerdict> => {
      if (!agentId)
        return connectionReadinessVerdict(requirements, null, { ...options, read: 'none' })
      const result = await refetch()
      const readiness = !result.isError ? (result.data ?? null) : null
      return connectionReadinessVerdict(requirements, readiness, {
        ...options,
        read: readiness ? 'ok' : 'failed',
      })
    },
    [agentId, refetch],
  )
  /** The item's credential definition, from readiness when the item has none. */
  const definitionKey = useCallback(
    async (req: ConnectionRequirement): Promise<string | null> => {
      const cached = connectionDefinitionKey(req, data)
      if (cached || !agentId || !req.resource.id) return cached
      const result = await refetch()
      return connectionDefinitionKey(req, result.isError ? null : result.data)
    },
    [agentId, data, refetch],
  )
  return { check, definitionKey }
}
