'use client'

import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import {
  useCreateGrant,
  useResourceAccess,
  useRevokeGrant,
  useTransferOwnership,
} from '@/lib/hooks/use-resource-sharing'
import type {
  AccessEntry,
  DelegatedAccount,
  AccessLevel,
  AccessSource,
  GrantPrincipalType,
  OwnershipTransfer,
  ShareLevel,
  ShareResourceType,
} from '@/lib/types/grant'
import type { PrincipalSearchType } from '@/lib/types/organization'

/** Marketplace items use a separate ACL adapter. */
export type ShareSurface = ShareResourceType | 'marketplace_item'

/** A recipient picked in the dialog. */
export interface ShareSubject {
  type: GrantPrincipalType
  id: string
  displayName: string
}

export interface ShareEntry {
  key: string
  /** Revoke handle (`grant_id` or the marketplace ACL user id). */
  revokeId: string | null
  principal: {
    type: GrantPrincipalType
    id: string
    displayName: string | null
    memberCount: number | null
  }
  /** `null` when the backend does not report a level (marketplace ACL rows). */
  level: AccessLevel | null
  source: AccessSource
  revocable: boolean
  expiresAt: string | null
}

export interface ShareSnapshot {
  entries: ShareEntry[]
  canShare: boolean
  canRevoke: boolean
  canGovern: boolean
  /** Accounts an agent lends (D17), confirmed before sharing; empty for other types. */
  delegations?: DelegatedAccount[]
}

export interface ShareRequest {
  principal: ShareSubject
  level: string
  expiresAt: string | null
  confirmDelegation: boolean
}

/**
 * What the dialog needs from a sharing API. `useResourceShareBackend` speaks the
 * E-01 grants API; marketplace items keep their ACL endpoints until I-04.
 */
export interface ShareBackend {
  surface: ShareSurface
  snapshot: ShareSnapshot | undefined
  isLoading: boolean
  error: unknown
  refetch: () => void
  /** `false` → list and revoke only (marketplace ACL until I-04). */
  allowsAdd: boolean
  levels: readonly string[]
  principalTypes: readonly PrincipalSearchType[]
  allowsExpiry: (level: string) => boolean
  share: (request: ShareRequest) => Promise<'confirmed' | 'pending' | 'unverified'>
  revoke: (entry: ShareEntry) => Promise<void>
  /** `null` when the surface has no ownership transfer. */
  transfer: ((body: OwnershipTransfer) => Promise<void>) | null
  pending: boolean
}

const FULL_LEVELS: readonly ShareLevel[] = ['consumer', 'viewer', 'editor', 'manager']
const CREDENTIAL_LEVELS: readonly ShareLevel[] = ['consumer', 'manager']
// Workflows: run it, or edit and publish it (workflow-starts-sharing-plan S6).
const WORKFLOW_LEVELS: readonly ShareLevel[] = ['consumer', 'editor']
const ROOM_LEVELS: readonly ShareLevel[] = ['member', 'editor', 'manager']

/** 10.1 levels per resource type (backend `share_targets.SHARE_TYPES`). */
export function shareLevelsFor(type: ShareResourceType): readonly ShareLevel[] {
  if (type === 'credential') return CREDENTIAL_LEVELS
  if (type === 'workflow') return WORKFLOW_LEVELS
  if (type === 'room') return ROOM_LEVELS
  return FULL_LEVELS
}

function toEntry(entry: AccessEntry): ShareEntry {
  const { principal } = entry
  return {
    key: `${entry.source}:${principal.type}:${principal.id}:${entry.grant_id ?? ''}`,
    revokeId: entry.grant_id,
    principal: {
      type: principal.type,
      id: principal.id,
      displayName: principal.display_name,
      memberCount: principal.member_count,
    },
    level: entry.level,
    source: entry.source,
    revocable: entry.revocable && entry.grant_id !== null,
    expiresAt: entry.expires_at,
  }
}

export function useResourceShareBackend(
  type: ShareResourceType,
  resourceId: string,
  enabled = true,
): ShareBackend {
  const access = useResourceAccess(type, resourceId, enabled)
  const create = useCreateGrant(type, resourceId)
  const revoke = useRevokeGrant(type, resourceId)
  const transfer = useTransferOwnership(type, resourceId)
  const { activeOrganization } = useActiveOrganization()
  const orgWide = type !== 'room' && activeOrganization?.capabilities.includes('cap_share_org_wide')
  const levels = shareLevelsFor(type)
  const permissions = access.data?.my_permissions ?? []

  return {
    surface: type,
    snapshot:
      access.data && !access.isError
        ? {
            entries: access.data.items.map(toEntry),
            canShare: permissions.includes('can_share'),
            canRevoke: permissions.includes('can_revoke'),
            canGovern: permissions.includes('can_govern'),
            delegations: access.data.delegations ?? [],
          }
        : undefined,
    isLoading: access.isLoading,
    error: access.error,
    refetch: () => void access.refetch(),
    allowsAdd: true,
    levels,
    principalTypes: orgWide ? ['user', 'group', 'org'] : ['user', 'group'],
    allowsExpiry: (level) => type === 'room' || (type === 'agent' && level === 'consumer'),
    share: async ({ principal, level, expiresAt, confirmDelegation }) => {
      const selected = levels.find((option) => option === level)
      if (!selected) throw new Error(`unsupported share level: ${level}`)
      if (principal.type === 'organization' && !orgWide) {
        throw new Error('Organization-wide sharing is unavailable')
      }
      const grant = await create.mutateAsync({
        principal: { type: principal.type, id: principal.id },
        level: selected,
        expires_at: expiresAt,
        confirm_delegation: confirmDelegation,
      })
      if (type !== 'room' || grant.projection_status === 'confirmed') return 'confirmed'
      return grant.projection_status === 'pending' && grant.grant_id && grant.granted_at
        ? 'pending'
        : 'unverified'
    },
    revoke: async (entry) => {
      if (entry.revokeId) await revoke.mutateAsync(entry.revokeId)
    },
    transfer: async (body) => {
      await transfer.mutateAsync(body)
    },
    pending: create.isPending || revoke.isPending || transfer.isPending,
  }
}
