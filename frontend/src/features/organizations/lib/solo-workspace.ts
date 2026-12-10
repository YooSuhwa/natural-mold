import type { OrganizationSummary, TenantOverview } from '@/lib/types/organization'

export function isSoloWorkspace(
  organization: OrganizationSummary | null | undefined,
  overview: Pick<TenantOverview, 'active_member_count'> | undefined,
): boolean {
  return organization?.tenant_kind === 'personal' && overview?.active_member_count === 1
}

export const MAKE_TEAM_HREF = '/settings/company/members?invite=1'
