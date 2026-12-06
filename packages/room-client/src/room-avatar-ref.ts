const uuidPathSegment = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

/** Room membership protects this relative path; the optional version selects the projected image. */
export function isRoomAuthorAvatarRef(
  roomId: string,
  kind: 'user' | 'agent',
  participantId: string,
  ref: string,
): boolean {
  if (!uuidPathSegment.test(roomId) || !uuidPathSegment.test(participantId)) return false
  const path = `/api/rooms/${roomId}/authors/${kind}/${participantId}/avatar`
  if (ref === path) return true
  const version = ref.slice(path.length)
  return ref.startsWith(path) && version.length === 19 && /^\?v=[a-f0-9]{16}$/.test(version)
}
