'use client'

import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { getOrganizationActivity } from '@/lib/api/organization-activity'
import { usageQueryKeys } from '@/lib/query-keys/usage'
import type { ActivityGrouping, ActivityScope } from '@/lib/types/organization-activity'

const policy = { retry: false, gcTime: 0, staleTime: 0 } as const

export function useOrganizationActivity<K extends 'calls' | 'tools' | 'approvals'>(
  scope: ActivityScope,
  tab: K,
  groupBy?: ActivityGrouping,
) {
  return useQuery({
    ...policy,
    queryKey: usageQueryKeys.activity(scope, tab, groupBy),
    queryFn: ({ signal }) => getOrganizationActivity(scope, tab, { group_by: groupBy }, signal),
  })
}

export function useOrganizationAttempts(scope: ActivityScope, errorKind: string) {
  return useInfiniteQuery({
    ...policy,
    queryKey: usageQueryKeys.activity(scope, 'attempts', errorKind),
    queryFn: ({ signal, pageParam }) =>
      getOrganizationActivity(
        scope,
        'attempts',
        { cursor: pageParam, error_kind: errorKind },
        signal,
      ),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  })
}
