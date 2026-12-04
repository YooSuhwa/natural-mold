'use client'

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { ApiError } from '@/lib/api/errors'
import type { RoomTimelineAssignment } from '@/lib/ag-ui/room-types'
import { useRoomFileCandidates } from '@/lib/hooks/use-room-files'

interface CandidateReview {
  readonly assignmentId: string
  readonly versionId: string
  readonly requestId: string
}

interface Selection {
  review: CandidateReview | null
  open: (assignmentId: string, versionId: string) => void
  close: () => void
}

const RoomFileSelection = createContext<Selection | null>(null)
export const useRoomFileSelection = () => useContext(RoomFileSelection)

/** Mounted within one signed-in user's active organization and selected room. Only opaque intent survives resnapshot. */
export function RoomFileSelectionProvider({ children }: { children: ReactNode }) {
  const [review, setReview] = useState<CandidateReview | null>(null)
  const open = useCallback((assignmentId: string, versionId: string) => {
    const requestId = crypto.randomUUID()
    setReview({ assignmentId, versionId, requestId })
  }, [])
  const close = useCallback(() => setReview(null), [])
  const value = useMemo(() => ({ review, open, close }), [review, open, close])
  return <RoomFileSelection.Provider value={value}>{children}</RoomFileSelection.Provider>
}

/** Reopen only after the server has bound the requester, original member period, task and exact private candidate. */
export function RestoreRoomFileReview({
  roomId,
  assignments,
  generation,
  onRestore,
}: {
  roomId: string
  assignments: readonly RoomTimelineAssignment[]
  generation: number
  onRestore: (id: string) => void
}) {
  const selection = useRoomFileSelection()
  const review = selection?.review
  const assignment =
    review &&
    assignments.find(
      (item) => item.id === review.assignmentId && item.detailAllowed && item.canPublish,
    )
  if (!review || !selection) return null
  return (
    <AuthorizedReview
      key={`${review.assignmentId}/${review.versionId}/${generation}`}
      roomId={roomId}
      assignment={assignment || undefined}
      review={review}
      generation={generation}
      clear={selection.close}
      onRestore={onRestore}
    />
  )
}

function AuthorizedReview({
  roomId,
  assignment,
  review,
  generation,
  clear,
  onRestore,
}: {
  roomId: string
  assignment?: RoomTimelineAssignment
  review: CandidateReview
  generation: number
  clear: () => void
  onRestore: (id: string) => void
}) {
  const list = useRoomFileCandidates(roomId, review.assignmentId, Boolean(assignment), generation)
  const found = list.data?.items.some((item) => item.id === review.versionId)
  const denied = list.error instanceof ApiError && [401, 403, 404].includes(list.error.status)
  useEffect(() => {
    if (!assignment || denied || found === false) clear()
    else if (found) onRestore(assignment.id)
  }, [assignment, denied, found, clear, onRestore])
  return null
}
