'use client'

import { useMemo, type ReactNode } from 'react'

import { AgentAccessProvider, agentAccessOf } from '@/components/agent/agent-access-context'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Skeleton } from '@/components/ui/skeleton'
import { ApiError, isTemporaryError } from '@/lib/api/client'
import { agentCan } from '@/lib/authz/permissions'
import { useAgent } from '@/lib/hooks/use-agents'
import type { RequestLevel } from '@/lib/types/access-request'

const SETTINGS_LEVELS: readonly RequestLevel[] = ['viewer', 'editor']
const CONFIG_REQUIRED = new ApiError(403, 'permission_required', 'can_view_config', {
  required: 'can_view_config',
  request_access: true,
})

export function AgentSettingsGate({ agentId, children }: { agentId: string; children: ReactNode }) {
  const { data: agent, isLoading, error, refetch } = useAgent(agentId)
  const access = useMemo(() => agentAccessOf(agent), [agent])

  if (isLoading) {
    return (
      <div className="flex flex-1 flex-col gap-4 p-6">
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-32 w-full" />
      </div>
    )
  }
  const failed = agent && isTemporaryError(error) ? null : error
  const denied = failed ?? (agent && !agentCan(agent, 'can_view_config') ? CONFIG_REQUIRED : null)
  if (denied) {
    return (
      <div className="flex flex-1 items-center justify-center p-6">
        <ApiErrorState
          error={denied}
          resource={{ type: 'agent', id: agentId, name: agent?.name, levels: SETTINGS_LEVELS }}
          onRetry={() => void refetch()}
        />
      </div>
    )
  }
  return <AgentAccessProvider access={access}>{children}</AgentAccessProvider>
}
