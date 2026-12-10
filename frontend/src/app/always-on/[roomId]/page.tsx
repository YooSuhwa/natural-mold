import { RoomAutomations } from '@/features/rooms/components/room-automations'
import { RoomUnavailable } from '@/features/rooms/components/room-detail-content'
import { canonicalRoomId } from '@/features/rooms/room-id'

export default async function RoomAlwaysOnPage({
  params,
}: {
  params: Promise<{ roomId: string }>
}) {
  const id = canonicalRoomId((await params).roomId)
  return id ? <RoomAutomations key={id} roomId={id} /> : <RoomUnavailable />
}
