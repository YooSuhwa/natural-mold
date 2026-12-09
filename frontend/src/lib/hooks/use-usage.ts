'use client'

import { useQuery } from '@tanstack/react-query'
import { usageApi } from '@/lib/api/usage'
import { usageQueryKeys } from '@/lib/query-keys/usage'
import type { UsageDailyParams } from '@/lib/types'

export function useUsageSummary(period?: string) {
  return useQuery({
    queryKey: usageQueryKeys.summary(period),
    queryFn: () => usageApi.summary(period),
    staleTime: 60_000,
  })
}

export function useDailyAggregate(params: UsageDailyParams) {
  return useQuery({
    queryKey: usageQueryKeys.daily(params),
    queryFn: () => usageApi.daily(params),
    staleTime: 60_000,
  })
}
