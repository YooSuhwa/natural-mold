'use client'

import { useCallback, useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'

import {
  RESOURCE_PERMISSION_BATCH,
  resourcePermissionsApi,
  type PermissionResourceType,
} from '@/lib/api/resource-permissions'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { grantQueryKeys } from '@/lib/query-keys/grants'
import type { OrgCapability } from '@/lib/types/organization'

export function useResourcePermissions(
  type: PermissionResourceType,
  ids: readonly (string | null | undefined)[],
) {
  const unique = useMemo(
    () => Array.from(new Set(ids.filter((id): id is string => !!id))).sort(),
    [ids],
  )
  const signature = unique.join(',')
  const query = useQuery({
    queryKey: grantQueryKeys.permissions(type, signature),
    queryFn: async () => {
      const answered = new Map<string, readonly string[]>()
      for (let i = 0; i < unique.length; i += RESOURCE_PERMISSION_BATCH) {
        const page = await resourcePermissionsApi.list(
          type,
          unique.slice(i, i + RESOURCE_PERMISSION_BATCH),
        )
        for (const item of page.items) answered.set(item.id, item.my_permissions)
      }
      return answered
    },
    enabled: unique.length > 0,
    staleTime: 30_000,
  })
  const data = query.data
  const permissionsOf = useCallback(
    (id: string | null | undefined): readonly string[] | undefined =>
      id ? data?.get(id) : undefined,
    [data],
  )
  return {
    permissionsOf,
    isLoading: query.isLoading,
    answered: query.isSuccess,
    error: query.error,
    refetch: query.refetch,
  }
}

export function useCapability(capability: OrgCapability): boolean {
  const { activeOrganization } = useActiveOrganization()
  if (!activeOrganization?.capabilities_enforced) return true
  return activeOrganization.capabilities.includes(capability)
}
