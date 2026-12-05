import { readRoomHistory, reportRoomRead } from '@/lib/ag-ui/room-client'

type Position = { direction: 'before' | 'after' | 'around'; value: string }
type ObservedRow = { messageId: string; proof: string }

export function readThreadPage(
  roomId: string,
  threadId: string,
  position: Position | null,
  signal: AbortSignal,
  options?: {
    firstUnread?: boolean
    limit?: number
    viewerCursor?: string
    onAdmissionWait?: () => void
  },
) {
  return readRoomHistory({ roomId, threadId, assignmentId: null }, position, signal, options)
}

export function readVisibleWindow(
  roomId: string,
  threadId: string | undefined,
  row: { id: string; cursor: string },
  signal: AbortSignal,
) {
  return readRoomHistory(
    { roomId, threadId, assignmentId: null },
    { direction: 'around', value: row.id },
    signal,
    { readEvidence: true, viewerCursor: row.cursor },
  )
}

export function acknowledgeVisibleRows(
  roomId: string,
  threadId: string | undefined,
  window: string,
  observed: ObservedRow[],
  signal: AbortSignal,
) {
  return reportRoomRead({ roomId, threadId, assignmentId: null }, window, { observed }, signal)
}

export async function readRoomMarkToken(roomId: string, signal: AbortSignal) {
  const page = await readRoomHistory({ roomId, assignmentId: null }, null, signal, {
    readEvidence: true,
    limit: 1,
  })
  return page.readWindow?.token
}

export function markRoomWindow(roomId: string, token: string, signal: AbortSignal) {
  return reportRoomRead({ roomId, assignmentId: null }, token, { markAll: true }, signal)
}
