import { canonicalRoomId } from '@/features/rooms/room-id'

export type RoomAnchor = { id: string; offset: number }
export const ROOM_LOCATION_STORAGE = 'moldy.room.positions.v1'
const visitField = 'moldyRoomVisit'
const maxEntries = 80
let generation = 0

export function clearRoomLocations() {
  generation++
  for (const storage of ['sessionStorage', 'localStorage'] as const) {
    try {
      window[storage].removeItem(ROOM_LOCATION_STORAGE)
    } catch {
      // Browser storage may be disabled.
    }
  }
}

function visitId() {
  const previous: unknown = window.history.state?.[visitField]
  if (typeof previous === 'string' && canonicalRoomId(previous)) return previous
  const id = crypto.randomUUID()
  window.history.replaceState({ ...window.history.state, [visitField]: id }, '')
  return id
}

type Entry = [string, RoomAnchor]
function entries(storage: Storage): Entry[] {
  const value: unknown = JSON.parse(storage.getItem(ROOM_LOCATION_STORAGE) ?? '[]')
  if (!Array.isArray(value)) return []
  return value.slice(-maxEntries).filter((entry): entry is Entry => {
    if (!Array.isArray(entry) || entry.length !== 2 || typeof entry[0] !== 'string') return false
    const anchor: unknown = entry[1]
    return (
      typeof anchor === 'object' &&
      anchor !== null &&
      'id' in anchor &&
      typeof anchor.id === 'string' &&
      canonicalRoomId(anchor.id) === anchor.id &&
      'offset' in anchor &&
      typeof anchor.offset === 'number' &&
      Number.isFinite(anchor.offset)
    )
  })
}

export function roomViewLocation(scope: string, threadId?: string) {
  const key = scope + '/' + (threadId ?? 'room')
  const visit = key + '/' + visitId()
  const created = generation
  function read(storage: 'sessionStorage' | 'localStorage'): RoomAnchor | undefined {
    if (generation !== created) return
    try {
      const values = new Map(entries(window[storage]))
      return (storage === 'sessionStorage' ? values.get(visit) : undefined) ?? values.get(key)
    } catch {
      return undefined
    }
  }
  function write(anchor: RoomAnchor) {
    if (generation !== created || !canonicalRoomId(anchor.id) || !Number.isFinite(anchor.offset))
      return
    for (const storage of ['sessionStorage', 'localStorage'] as const) {
      try {
        const device = window[storage]
        const keys = storage === 'sessionStorage' ? [visit, key] : [key]
        const saved = entries(device).filter(([id]) => !keys.includes(id))
        for (const k of keys) saved.push([k, { id: anchor.id, offset: anchor.offset }])
        device.setItem(ROOM_LOCATION_STORAGE, JSON.stringify(saved.slice(-maxEntries)))
      } catch {
        // Restoring server history remains available when storage is blocked or full.
      }
    }
  }
  return { visit: () => read('sessionStorage'), device: () => read('localStorage'), write }
}
