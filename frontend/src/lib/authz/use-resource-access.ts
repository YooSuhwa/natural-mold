'use client'

import { useCallback, useMemo } from 'react'

import type { PermissionResourceType } from '@/lib/api/resource-permissions'
import { useResourcePermissions } from '@/lib/hooks/use-resource-permissions'

import type { PermissionSource } from './permissions'
import { usePermissionCheck } from './use-permission'

export interface AccessRow {
  id: string
  user_id?: string | null
  is_system?: boolean
}

const READ_ONLY: ReadonlySet<string> = new Set(['can_use', 'can_view'])

function sourceOf(row: AccessRow, myPermissions: readonly string[] | undefined): PermissionSource {
  const hasOwner = 'user_id' in row
  return {
    myPermissions,
    ownerId: hasOwner ? row.user_id : null,
    isSystem: row.is_system ?? (hasOwner && row.user_id === null),
  }
}

export function useResourceAccess(
  type: PermissionResourceType,
  rows: readonly AccessRow[] | null | undefined,
) {
  const ids = useMemo(() => (rows ?? []).map((row) => row.id), [rows])
  const { permissionsOf, answered, error, refetch } = useResourcePermissions(type, ids)
  const check = usePermissionCheck()
  const can = useCallback(
    (row: AccessRow | null | undefined, permission: string): boolean => {
      if (!row) return false
      const answer = permissionsOf(row.id)
      if (!answer && READ_ONLY.has(permission)) return true
      return check(sourceOf(row, answer), permission)
    },
    [check, permissionsOf],
  )
  return { can, permissionsOf, answered, error, refetch }
}
