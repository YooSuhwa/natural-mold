'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId } from 'react'

import { grantsApi } from '@/lib/api/grants'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { credentialQueryKeys } from '@/lib/query-keys/credentials'
import { grantQueryKeys } from '@/lib/query-keys/grants'
import { mcpServerQueryKeys } from '@/lib/query-keys/mcp-servers'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import { toolQueryKeys } from '@/lib/query-keys/tools'
import { workflowQueryKeys } from '@/lib/query-keys/workflows'
import type { GrantCreate, OwnershipTransfer, ShareResourceType } from '@/lib/types/grant'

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
  const invalidate = useInvalidateSharing(type, id)
  return useMutation({
    mutationFn: (body: GrantCreate) => grantsApi.create(type, id, body),
    onSuccess: invalidate,
  })
}

export function useRevokeGrant(type: ShareResourceType, id: string) {
  const invalidate = useInvalidateSharing(type, id)
  return useMutation({
    mutationFn: (grantId: string) => grantsApi.revoke(grantId),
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
