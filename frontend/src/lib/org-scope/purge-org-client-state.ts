import type { QueryClient } from '@tanstack/react-query'

import { isRetainedAcrossOrgSwitch } from '@/lib/query-keys/organizations'
import { resetOrgScopedModuleState } from './org-scope-reset'
import { clearOrgScopedStorage } from './org-scoped-storage'

export async function purgeOrgClientState(queryClient: QueryClient): Promise<void> {
  const isOrgScoped = (query: { queryKey: readonly unknown[] }) =>
    !isRetainedAcrossOrgSwitch(query.queryKey)
  await queryClient.cancelQueries({ predicate: isOrgScoped })
  queryClient.removeQueries({ predicate: isOrgScoped })
  clearOrgScopedStorage()
  resetOrgScopedModuleState()
}
