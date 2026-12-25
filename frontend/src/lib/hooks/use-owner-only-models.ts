'use client'

import { useQuery } from '@tanstack/react-query'

import { agentsApi } from '@/lib/api/agents'
import { agentQueryKeys } from '@/lib/query-keys/agents'

const NONE: ReadonlySet<string> = new Set()

export function useOwnerOnlyModels(agentId: string | null) {
  const { data } = useQuery({
    queryKey: agentQueryKeys.ownerOnlyModels(agentId ?? ''),
    queryFn: () => agentsApi.ownerOnlyModels(agentId ?? ''),
    enabled: !!agentId,
    select: toSets,
  })
  return data ?? { models: NONE, fallbacks: NONE }
}

function toSets(found: Awaited<ReturnType<typeof agentsApi.ownerOnlyModels>>) {
  return { models: new Set(found.model_ids), fallbacks: new Set(found.fallback_ids) }
}
