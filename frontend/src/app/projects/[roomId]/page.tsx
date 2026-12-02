import { RoomDetailContent, RoomUnavailable } from '@/features/rooms/components/room-detail-content'
import { canonicalRoomId } from '@/features/rooms/room-id'

export default async function ProjectRoomPage({ params }: { params: Promise<{ roomId: string }> }) {
  const { roomId } = await params
  const id = canonicalRoomId(roomId)
  return id ? <RoomDetailContent key={id} roomId={id} /> : <RoomUnavailable />
}
