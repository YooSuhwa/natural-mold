'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { connectionProvidersApi } from '@/lib/api/connections'
import { connectionKeys } from '@/lib/query-keys/connections'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import { tenantAdminKeys } from '@/lib/query-keys/tenant-admin'

export function useConnectionProviders(tenantId: string) {
  const client = useQueryClient()
  const list = useQuery({
    queryKey: connectionKeys.providers(tenantId),
    queryFn: () => connectionProvidersApi.list(tenantId),
    enabled: !!tenantId,
    retry: false,
  })
  const save = useMutation({
    mutationFn: ({ key, enabled, version }: { key: string; enabled: boolean; version: string }) =>
      connectionProvidersApi.update(tenantId, key, enabled, version),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: tenantAdminKeys.all(tenantId) }),
        client.invalidateQueries({ queryKey: organizationQueryKeys.tenantOverview(tenantId) }),
        client.invalidateQueries({ queryKey: connectionKeys.all }),
      ])
    },
    onError: () => client.invalidateQueries({ queryKey: connectionKeys.providers(tenantId) }),
  })
  return { list, save }
}
