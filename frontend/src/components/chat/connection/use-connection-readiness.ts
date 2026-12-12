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
