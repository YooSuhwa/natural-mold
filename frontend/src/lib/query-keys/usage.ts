import type { ActivityPages, ActivityScope } from '@/lib/types/organization-activity'
import type { UsageDailyParams } from '@/lib/types/usage'

const personal = ['usage', 'me'] as const
function member(userId: string | undefined, orgId: string | undefined) {
  return [...personal, userId, orgId] as const
}

export const usageQueryKeys = {
  personal,
  activity: (scope: ActivityScope, tab: keyof ActivityPages, filter?: string) =>
    ['usage', 'organization', scope.userId, scope.orgId, scope.range, tab, filter] as const,
  memberLimits: (userId: string | undefined, orgId: string | undefined) =>
    [...member(userId, orgId), 'limits'] as const,
  memberDaily: (userId: string | undefined, orgId: string | undefined, params: UsageDailyParams) =>
    [...member(userId, orgId), 'daily', params] as const,
  summary: (period?: string) => ['usage', 'summary', period] as const,
  daily: (params: UsageDailyParams) => ['usage', 'daily', params] as const,
}
