import type { RoomAnchor, roomViewLocation } from '@/lib/rooms/room-view-location'
import { RoomReadDenied } from '@/lib/ag-ui/room-observation'
import type { RoomPage } from '@/lib/ag-ui/room-types'

export interface RoomViewEntry {
  page: RoomPage
  anchor?: RoomAnchor
  missing?: boolean
}
type ReadEntryPage = (id?: string, firstUnread?: boolean) => Promise<RoomPage>

export async function resolveRoomEntry(
  location: ReturnType<typeof roomViewLocation>,
  explicit: string | null,
  read: ReadEntryPage,
): Promise<RoomViewEntry> {
  let missing = false
  const attempted = new Set<string>()
  async function around(anchor?: RoomAnchor) {
    if (!anchor || attempted.has(anchor.id)) return
    attempted.add(anchor.id)
    try {
      const page = await read(anchor.id)
      if (page.messages.some((m) => m.id === anchor.id)) return { page, anchor }
    } catch (error) {
      if (!(error instanceof RoomReadDenied)) throw error
    }
    missing = true
  }
  const requested = await around(explicit ? { id: explicit, offset: 0 } : undefined)
  if (requested) return requested
  const visit = await around(location.visit())
  if (visit) return { ...visit, missing }
  const page = await read(undefined, true)
  if (page.firstUnreadId) return { page, anchor: { id: page.firstUnreadId, offset: 0 }, missing }
  const device = await around(location.device())
  return device ? { ...device, missing } : { page, missing }
}
