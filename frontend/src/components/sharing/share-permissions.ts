export function canShareResource({
  myPermissions,
  ownerId,
  currentUserId,
}: {
  myPermissions?: readonly string[] | null
  ownerId?: string | null
  currentUserId: string | null | undefined
}): boolean {
  if (myPermissions) return myPermissions.includes('can_share')
  if (ownerId !== undefined) return !!ownerId && ownerId === currentUserId
  return true
}

export function isSharedWithMe(
  ownerId: string | null | undefined,
  currentUserId: string | null | undefined,
): boolean {
  return !!ownerId && !!currentUserId && ownerId !== currentUserId
}
