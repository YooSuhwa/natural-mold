'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId } from 'react'

import { grantsApi } from '@/lib/api/grants'
import { ApiError } from '@/lib/api/errors'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { credentialQueryKeys } from '@/lib/query-keys/credentials'
import { grantQueryKeys } from '@/lib/query-keys/grants'
import { mcpServerQueryKeys } from '@/lib/query-keys/mcp-servers'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import { toolQueryKeys } from '@/lib/query-keys/tools'
import { workflowQueryKeys } from '@/lib/query-keys/workflows'
import type {
  GrantCreate,
  OwnershipTransfer,
  RoomGrantProjectionWatch,
  ShareResourceType,
} from '@/lib/types/grant'

/** Resource list roots refreshed after any sharing change (owner badges, menus). */
const RESOURCE_ROOTS: Record<ShareResourceType, readonly string[]> = {
  agent: agentQueryKeys.all,
  skill: skillQueryKeys.all,
  tool: toolQueryKeys.all,
  mcp_server: mcpServerQueryKeys.all,
  credential: credentialQueryKeys.all,
  workflow: workflowQueryKeys.all,
  room: roomQueryKeys.all,
}

export function useResourceAccess(type: ShareResourceType, id: string, enabled = true) {
  const viewId = useId()
  const key = grantQueryKeys.access(type, id)
  return useQuery({
    // A newly opened Room needs its own server decision even if an earlier read is in flight.
    queryKey: type === 'room' ? [...key, viewId] : key,
    queryFn: () => grantsApi.access(type, id),
    enabled: enabled && !!id,
    retry: false,
    ...(type === 'room' && {
      gcTime: 0,
      staleTime: 0,
      refetchInterval: 15_000,
      refetchOnMount: 'always' as const,
      refetchOnWindowFocus: 'always' as const,
    }),
  })
}

/** Grants of the resource plus its list root (share badges, menus, visibility). */
function useInvalidateSharing(type: ShareResourceType, id: string) {
  const qc = useQueryClient()
  return () =>
    Promise.all([
      qc.invalidateQueries({ queryKey: grantQueryKeys.resource(type, id) }),
      qc.invalidateQueries({ queryKey: RESOURCE_ROOTS[type] }),
    ])
}

export function useCreateGrant(type: ShareResourceType, id: string) {
  const client = useQueryClient()
  const scope = currentOrgScope()
  const invalidate = useInvalidateSharing(type, id)
  const checkScope = () => {
    if (type === 'room' && !isOrgScopeCurrent(scope)) {
      throw new DOMException('Active organization changed', 'AbortError')
    }
  }
  return useMutation({
    mutationFn: async (body: GrantCreate) => {
      checkScope()
      const result = await grantsApi.create(type, id, body)
      checkScope()
      return result
    },
    onSuccess: async (grant) => {
      if (type === 'room') {
        checkScope()
        const key = grantQueryKeys.roomProjectionWatches(id)
        const pending = grant.projection_status === 'pending' && grant.grant_id && grant.granted_at
        client.setQueryData<RoomGrantProjectionWatch[]>(key, (watches) => {
          if (!pending && !watches?.some((watch) => watch.grantId === grant.grant_id))
            return watches
          const rest = (watches ?? []).filter((watch) => watch.grantId !== grant.grant_id)
          return pending
            ? [...rest, { grantId: grant.grant_id, grantedAt: grant.granted_at }]
            : rest
        })
      }
      await invalidate()
      checkScope()
    },
    onError: (error) => {
      if (
        type === 'room' &&
        isOrgScopeCurrent(scope) &&
        error instanceof ApiError &&
        [403, 404, 409].includes(error.status)
      )
        return invalidate()
    },
  })
}

export function useRevokeGrant(type: ShareResourceType, id: string) {
  const client = useQueryClient()
  const scope = currentOrgScope()
  const invalidate = useInvalidateSharing(type, id)
  return useMutation({
    mutationFn: (grantId: string) => grantsApi.revoke(grantId),
    onSuccess: (_, grantId) => {
      if (type === 'room' && isOrgScopeCurrent(scope)) {
        client.setQueryData<RoomGrantProjectionWatch[]>(
          grantQueryKeys.roomProjectionWatches(id),
          (watches) => watches?.filter((watch) => watch.grantId !== grantId),
        )
      }
    },
    // A concurrent revoke (another tab) also lands here: refresh either way.
    onSettled: invalidate,
  })
}

export function useTransferOwnership(type: ShareResourceType, id: string) {
  const invalidate = useInvalidateSharing(type, id)
  return useMutation({
    mutationFn: (body: OwnershipTransfer) => grantsApi.transfer(type, id, body),
    onSuccess: invalidate,
  })
}
