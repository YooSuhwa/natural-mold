'use client'

import { builderApi } from '@/lib/api/builder'
import { roomsApi } from '@/lib/api/rooms'
import { useRoomQuery } from '@/lib/hooks/use-rooms'

export const roomBuilderActions = {
  start: builderApi.start,
  roomReturn: builderApi.roomReturn,
  inviteAgent: roomsApi.inviteAgent,
}

export function useRoomBuilderReturn(roomId: string, sessionId: string | null) {
  return useRoomQuery(
    ['builder-return', roomId, sessionId],
    async (signal) => {
      if (!sessionId) return null
      const { room_id, agent_id, open, own_request, confirmation_key } =
        await builderApi.roomReturn(sessionId, signal)
      return room_id === roomId && confirmation_key && agent_id
        ? { agent_id, open, own_request }
        : null
    },
    !!sessionId,
  )
}
