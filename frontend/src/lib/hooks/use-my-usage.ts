'use client'

import { usageQueryKeys } from '@/lib/query-keys/usage'
import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSession } from '@/lib/auth/session'
import { usageApi } from '@/lib/api/usage'
import { useActiveOrganization } from './use-organizations'
import type { UsageDailyParams } from '@/lib/types/usage'

function useUsageScope() {
  const user = useSession()
  const org = useActiveOrganization()
  const orgId = org.activeOrganization?.id
  return {
    userId: user.data?.id,
    orgId,
    ready: !!user.data?.id && !!orgId && !user.isError && !org.isError,
    error: user.isError || org.isError,
    retryScope: () => Promise.all([user.refetch(), org.refetch()]),
  }
}

const refresh = {
  staleTime: 0,
  refetchInterval: 30_000,
  refetchOnWindowFocus: 'always',
  retry: false,
} as const

export function useMyUsageBudget(enabled = true) {
  const scope = useUsageScope()
  const query = useQuery({
    queryKey: usageQueryKeys.memberLimits(scope.userId, scope.orgId),
    enabled: enabled && scope.ready,
    queryFn: async ({ signal }) => {
      const result = await usageApi.myLimits(signal)
      if (result.org_id !== scope.orgId) throw new Error('usage_scope_changed')
      return result
    },
    ...refresh,
  })
  const { data, refetch } = query
  useEffect(() => {
    if (!enabled || !data) return
    const now = Date.now()
    const resets = [data.month_totals.resets_at, ...data.periods.map((p) => p.resets_at)]
      .map(Date.parse)
      .filter((time) => time > now)
    if (!resets.length) return
    const timer = window.setTimeout(
      () => void refetch(),
      Math.min(Math.min(...resets) - now + 25, 2_147_483_647),
    )
    return () => window.clearTimeout(timer)
  }, [data, enabled, refetch])
  return {
    ...query,
    data: scope.ready && !query.isError ? data : undefined,
    isError: scope.error || query.isError,
    retry: scope.error ? scope.retryScope : refetch,
  }
}

export function useMyDailyUsage(params: UsageDailyParams) {
  const scope = useUsageScope()
  const query = useQuery({
    queryKey: usageQueryKeys.memberDaily(scope.userId, scope.orgId, params),
    queryFn: ({ signal }) => usageApi.myDaily(params, signal),
    enabled: scope.ready,
    ...refresh,
  })
  return {
    ...query,
    data: scope.ready && !query.isError ? query.data : undefined,
    isError: scope.error || query.isError,
    retry: scope.error ? scope.retryScope : query.refetch,
  }
}
