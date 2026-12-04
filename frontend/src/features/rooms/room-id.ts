const ROOM_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const COMPACT_ROOM_ID_PATTERN =
  /^([0-9a-f]{8})([0-9a-f]{4})([0-9a-f]{4})([0-9a-f]{4})([0-9a-f]{12})$/i

/** Match the UUID forms accepted by the room API and use one query key for their detail. */
export function canonicalRoomId(segment: string): string | null {
  let value: string
  try {
    value = decodeURIComponent(segment)
  } catch {
    return null
  }
  const compact = COMPACT_ROOM_ID_PATTERN.exec(value)
  if (compact) return compact.slice(1).join('-').toLowerCase()
  if (value.startsWith('{') && value.endsWith('}')) value = value.slice(1, -1)
  else if (value.startsWith('urn:uuid:')) value = value.slice('urn:uuid:'.length)
  return ROOM_ID_PATTERN.test(value) ? value.toLowerCase() : null
}
