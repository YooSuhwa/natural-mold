import type {
  OrgCapability,
  OrgControlPermission,
  OrganizationSummary,
} from '@/lib/types/organization'

export interface OrgAccess {
  canManageMembers: boolean
  canManagePolicy: boolean
  canReadGrants: boolean
  canViewUsage: boolean
  hasCapability: (capability: OrgCapability) => boolean
}

export function orgAccess(
  summary: OrganizationSummary | null | undefined,
  permissions?: readonly OrgControlPermission[] | null,
): OrgAccess {
  const roles = summary?.roles ?? []
  const isAdmin = roles.includes('admin')
  const canManageMembers = permissions ? permissions.includes('can_manage_members') : isAdmin
  const canManagePolicy = permissions ? permissions.includes('can_manage_policy') : isAdmin
  const capabilities = summary?.capabilities ?? []
  return {
    canManageMembers,
    canManagePolicy,
    canReadGrants: canManageMembers,
    canViewUsage: isAdmin || roles.includes('auditor'),
    hasCapability: (capability) => capabilities.includes(capability),
  }
}
