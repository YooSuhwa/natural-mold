import type { ActivityPages, ActivityScope } from '@/lib/types/organization-activity'
import { apiFetch } from './client'

export function getOrganizationActivity<K extends keyof ActivityPages>(
  scope: ActivityScope,
  tab: K,
  options: Record<string, string | undefined>,
  signal: AbortSignal,
) {
  const params = new URLSearchParams(scope.range)
  for (const [key, value] of Object.entries(options)) {
    if (value) params.set(key, value)
  }
  return apiFetch<ActivityPages[K]>(
    `/api/orgs/${encodeURIComponent(scope.orgId)}/usage/${tab}?${params}`,
    { signal },
  )
}
