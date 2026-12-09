export interface PermissionSource {
  myPermissions?: readonly string[] | null
  ownerId?: string | null
  isSystem?: boolean
}

const PLATFORM_PERMISSIONS: ReadonlySet<string> = new Set(['can_use', 'can_view', 'can_run'])

export function hasPermission(
  source: PermissionSource,
  permission: string,
  currentUserId: string | null | undefined,
): boolean {
  if (source.myPermissions) return source.myPermissions.includes(permission)
  if (source.isSystem) return PLATFORM_PERMISSIONS.has(permission)
  if (source.ownerId === undefined) return true
  return !!source.ownerId && source.ownerId === currentUserId
}

export function agentPermissions(
  agent: { my_permissions?: readonly string[] | null; view?: string } | null | undefined,
): readonly string[] | null {
  if (!agent) return null
  if (agent.my_permissions) return agent.my_permissions
  return agent.view === 'runner' ? ['can_run'] : null
}

export function agentCan(
  agent: { my_permissions?: readonly string[] | null; view?: string } | null | undefined,
  permission: string,
): boolean {
  const permissions = agentPermissions(agent)
  return permissions ? permissions.includes(permission) : true
}
