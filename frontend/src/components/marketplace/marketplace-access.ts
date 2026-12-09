'use client'

import { useCallback, useMemo } from 'react'

import { useResourcePermissions } from '@/lib/hooks/use-resource-permissions'

export interface MarketplaceItemAccess {
  canManage: boolean
  canInstall: boolean
}

export function marketplaceItemAccess(
  permissions: readonly string[] | undefined,
  answered: boolean,
): MarketplaceItemAccess {
  if (permissions) {
    return {
      canManage: permissions.includes('can_manage'),
      canInstall: permissions.includes('can_install'),
    }
  }
  return { canManage: false, canInstall: !answered }
}

export function useMarketplaceItemAccess(ids: readonly (string | null | undefined)[]) {
  const { permissionsOf, answered, error, refetch } = useResourcePermissions(
    'marketplace_item',
    ids,
  )
  const accessOf = useCallback(
    (id: string | null | undefined) => marketplaceItemAccess(permissionsOf(id), answered),
    [answered, permissionsOf],
  )
  return useMemo(() => ({ accessOf, error, refetch }), [accessOf, error, refetch])
}
