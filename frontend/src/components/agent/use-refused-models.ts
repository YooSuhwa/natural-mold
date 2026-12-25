'use client'

import { useAgentAccess } from '@/components/agent/agent-access-context'
import { useOwnerOnlyModels } from '@/lib/hooks/use-owner-only-models'

export function useRefusedModels() {
  const { canEdit, ownerOnly, modelKey } = useAgentAccess()
  const asks = canEdit && ownerOnly.has('model_connection')
  return useOwnerOnlyModels(asks ? (modelKey?.agentId ?? null) : null)
}
