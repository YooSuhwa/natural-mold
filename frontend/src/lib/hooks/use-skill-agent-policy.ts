'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { z } from 'zod'
import { ApiError, apiFetchResponse, throwApiError } from '@/lib/api/client'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import { tenantPath } from '@/lib/api/tenant-admin'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import { tenantAdminKeys } from '@/lib/query-keys/tenant-admin'

export interface AgentPolicyDraft {
  enabled: boolean
  etag: string
}

const schema = z.object({ enabled: z.boolean(), invalid: z.boolean() })

async function request(path: string, options: RequestInit) {
  const response = await apiFetchResponse(path, options)
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  const etag = response.headers.get('ETag')
  const policy = schema.parse(await response.json())
  if (!etag || (policy.invalid && policy.enabled)) throw Error('invalid_policy')
  return { ...policy, etag }
}

export function useSkillAgentPolicy(tenantId: string, scope: string) {
  const cache = useQueryClient()
  const queryKey = skillQueryKeys.agentPolicy(tenantId, scope)
  const path = tenantPath(tenantId, '/guardrails/skill-agent-evaluation')
  const read = useQuery({
    queryKey,
    queryFn: ({ signal }) => request(path, { signal, cache: 'no-store' }),
    retry: false,
  })
  const update = useMutation({
    mutationFn: ({ enabled, etag }: AgentPolicyDraft) =>
      request(path, {
        method: 'PUT',
        headers: { 'If-Match': etag },
        body: JSON.stringify({ enabled }),
      }),
    retry: false,
    onSuccess: async (saved) => {
      await cache.cancelQueries({ queryKey })
      if (cache.getQueryState(queryKey)) cache.setQueryData(queryKey, saved)
      await Promise.all([
        cache.invalidateQueries({ queryKey: skillQueryKeys.intakePolicy(tenantId) }),
        cache.invalidateQueries({ queryKey: tenantAdminKeys.all(tenantId), refetchType: 'none' }),
        cache.invalidateQueries({
          queryKey: skillQueryKeys.all,
          predicate: ({ queryKey }) =>
            queryKey.includes(tenantId) && queryKey.includes('agent-availability'),
        }),
      ])
    },
    onError: async (error) => {
      if (error instanceof ApiError && [412, 428].includes(error.status)) {
        await cache.invalidateQueries({ queryKey })
      }
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
        await cache.invalidateQueries({ queryKey: organizationQueryKeys.tenantOverview(tenantId) })
      }
    },
  })
  return { read, update }
}
