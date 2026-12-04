'use client'

import { useCallback, useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { roomFilesApi } from '@/lib/api/room-files'
import { useRoomQuery, useRoomsAvailability } from '@/lib/hooks/use-rooms'
import { roomQueryKeys } from '@/lib/query-keys/rooms'

export function useRoomFileVersions(roomId: string, enabled = true, resetGeneration = 0) {
  return useRoomQuery(
    ['file-versions', roomId, resetGeneration],
    (signal) => roomFilesApi.list(roomId, signal),
    Boolean(roomId) && enabled,
  )
}

export function useRoomFileCandidates(
  roomId: string,
  assignmentId: string,
  enabled: boolean,
  resetGeneration = 0,
) {
  return useRoomQuery(
    ['file-candidates', roomId, assignmentId, resetGeneration],
    (signal) => roomFilesApi.candidates(roomId, assignmentId, signal, true),
    Boolean(roomId && assignmentId) && enabled,
  )
}

export function useInvalidateRoomFiles(roomId: string) {
  const queryClient = useQueryClient()
  const { orgId, userId } = useRoomsAvailability()
  return useCallback(() => {
    void Promise.all(
      ['file-versions', 'file-candidates'].map((kind) =>
        queryClient.invalidateQueries({
          queryKey: roomQueryKeys.query(orgId, userId, kind, roomId),
        }),
      ),
    )
  }, [queryClient, orgId, userId, roomId])
}

/** The room reader signals visible file changes only, independently of its replay cursor. */
export function useRefreshRoomFiles(roomId: string, fileRevision: string) {
  const invalidate = useInvalidateRoomFiles(roomId)
  const previous = useRef({ roomId, fileRevision })
  useEffect(() => {
    if (previous.current.roomId === roomId && previous.current.fileRevision !== fileRevision)
      invalidate()
    previous.current = { roomId, fileRevision }
  }, [roomId, fileRevision, invalidate])
}
