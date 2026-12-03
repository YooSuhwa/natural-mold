'use client'

import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { LoaderCircleIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { RoomFilesPanel } from '@/features/rooms/components/room-files-panel'
import { useRefreshRoomFiles } from '@/lib/hooks/use-room-files'
import { loadOlderRoomMessages, observeRoom, submitRoomCommand } from '@/lib/ag-ui/room-client'
import { RoomTimelineStore, type RoomReadStatus } from '@/lib/ag-ui/room-store'
import type { RoomCommand, RoomTimelineAssignment } from '@/lib/ag-ui/room-types'
import { currentOrgScope, signalForOrgScope } from '@/lib/org-scope/org-scope-signal'
import type { RoomDetail } from '@/lib/types/room'
import { RoomAssignmentDetail } from '../room/room-assignment-detail'
import { RoomTimeline } from './room-timeline'

function useRoomObservation(roomId: string, assignmentId: string | null = null) {
  // Both callers key their component by the room or assignment. Observers never
  // reuse an authorized projection in a different scope.
  const [store] = useState(() => new RoomTimelineStore(roomId, assignmentId))
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot)
  const active = useRef<AbortSignal | null>(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    const signal =
      signalForOrgScope(currentOrgScope(), '/api/rooms', controller.signal) ?? controller.signal
    active.current = signal
    void observeRoom(store, signal).catch(() => {
      if (!signal.aborted) store.clear('error')
    })
    return () => {
      active.current = null
      controller.abort()
    }
  }, [store, attempt])
  function retry() {
    store.clear('connecting')
    setAttempt((value) => value + 1)
  }
  function signal() {
    if (!active.current || store.getSnapshot().status !== 'ready')
      throw new DOMException('Room read scope is no longer active', 'AbortError')
    active.current.throwIfAborted()
    return active.current
  }
  async function submit(command: RoomCommand, id: string) {
    const scope = signal()
    const epoch = store.getSnapshot().resetGeneration
    await submitRoomCommand(roomId, command, id, scope)
    scope.throwIfAborted()
    if (store.getSnapshot().resetGeneration !== epoch)
      throw new DOMException('Room visibility changed', 'AbortError')
  }
  return { state, retry, submit, loadOlder: () => loadOlderRoomMessages(store, signal()) }
}

function ObservationStatus({ status, retry }: { status: RoomReadStatus; retry: () => void }) {
  const t = useTranslations('roomChat')
  return (
    <div className="moldy-muted-panel flex items-center gap-2 p-4 text-sm" role="status">
      {(status === 'connecting' || status === 'retrying') && (
        <LoaderCircleIcon aria-hidden="true" className="size-4 motion-safe:animate-spin" />
      )}
      {t(status === 'ready' ? 'connecting' : status)}
      {(status === 'error' || status === 'denied') && (
        <Button size="sm" variant="outline" onClick={retry}>
          {t('retry')}
        </Button>
      )}
    </div>
  )
}

type SubmitCommand = (command: RoomCommand, clientRequestId: string) => Promise<void>

function ObservedAssignment({
  roomId,
  assignment,
  onClose,
  onOpenFile,
  submit,
}: {
  roomId: string
  assignment: RoomTimelineAssignment
  onClose: () => void
  onOpenFile: (id: string) => void
  submit: SubmitCommand
}) {
  const { state } = useRoomObservation(roomId, assignment.id)
  return (
    <RoomAssignmentDetail
      roomId={roomId}
      assignment={assignment}
      state={state}
      onClose={onClose}
      onOpenFile={onOpenFile}
      onPublish={(item, id) =>
        submit(
          {
            operation: 'room_publish',
            assignmentId: assignment.id,
            resultId: item.id,
            expectedVersion: item.version,
          },
          id,
        )
      }
    />
  )
}

export function RoomChat({
  room,
  surface = 'chat',
}: {
  room: RoomDetail
  surface?: 'chat' | 'files'
}) {
  const { state, retry, submit, loadOlder } = useRoomObservation(room.id)
  const fileRevision = JSON.stringify([
    state.resetGeneration,
    state.items
      .filter((item) => item.kind === 'file')
      .map((item) => [item.id, item.version, item.status]),
  ])
  useRefreshRoomFiles(room.id, fileRevision)
  // EOF or admission backoff can resume from the last applied cursor. A policy
  // or membership reset clears the cursor and removes this entire protected surface.
  const reconnecting = state.status === 'retrying' && state.cursor !== null
  if (state.status !== 'ready' && !reconnecting)
    return <ObservationStatus status={state.status} retry={retry} />
  if (surface === 'files')
    return (
      <RoomFilesPanel
        key={state.resetGeneration}
        roomId={room.id}
        canEdit={!room.archived_at && room.permissions.includes('can_edit_room')}
        canRevoke={
          room.permissions.includes('can_revoke') ||
          (!room.archived_at && room.permissions.includes('can_edit_room'))
        }
        resetGeneration={state.resetGeneration}
      />
    )
  return (
    <>
      {reconnecting && <ObservationStatus status={state.status} retry={retry} />}
      <RoomTimeline
        key={state.resetGeneration}
        room={room}
        state={state}
        submit={submit}
        loadOlder={loadOlder}
        renderAssignment={(assignment, onClose, onOpenFile) => (
          <ObservedAssignment
            key={assignment.id}
            roomId={room.id}
            assignment={assignment}
            onClose={onClose}
            onOpenFile={onOpenFile}
            submit={submit}
          />
        )}
      />
    </>
  )
}
