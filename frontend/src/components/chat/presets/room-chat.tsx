'use client'

import { changeRoomLayer, useRoomPanelLocation } from '@/features/rooms/room-panel-navigation'

import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { canonicalRoomId } from '@/features/rooms/room-id'
import { roomViewLocation } from '@/lib/rooms/room-view-location'
import { resolveRoomEntry } from './room-entry'
import { LoaderCircleIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import {
  RestoreRoomFileReview,
  RoomFileSelectionProvider,
  useRoomFileSelection,
} from '@/features/rooms/components/room-file-selection'
import { RoomSharedFilePreview } from '@/features/rooms/components/room-files-preview'
import { RoomFilesPanel } from '@/features/rooms/components/room-files-panel'
import { useRefreshRoomFiles } from '@/lib/hooks/use-room-files'
import {
  loadOlderRoomMessages,
  readRoomHistory,
  loadRoomInlineWait,
  observeRoom,
  submitRoomCommand,
} from '@/lib/ag-ui/room-client'
import { RoomTimelineStore, type RoomReadStatus } from '@/lib/ag-ui/room-store'
import type { RoomCommand, RoomTimelineAssignment, RoomTimelineItem } from '@/lib/ag-ui/room-types'
import { currentOrgScope, signalForOrgScope } from '@/lib/org-scope/org-scope-signal'
import type { RoomDetail } from '@/lib/types/room'
import { RoomAssignmentDetail } from '../room/room-assignment-detail'
import { useRoomDeleteWork } from '../room/room-delete-work'
import { RoomInlineWait } from '../room/room-inline-wait'
import type { RoomAnswerHandler } from '../room/room-wait-answer'
import { RoomTimeline } from './room-timeline'

function useRoomObservation(
  roomId: string,
  assignmentId: string | null = null,
  locationScope?: string | null,
) {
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
    const location = locationScope && !assignmentId ? roomViewLocation(locationScope) : null
    const params = new URLSearchParams(window.location.search)
    let explicit =
      params.has('thread') && params.has('notice') && !params.has('item')
        ? canonicalRoomId(params.get('thread') ?? '')
        : !params.has('thread') && !params.has('panel') && !params.has('assignment')
          ? canonicalRoomId(params.get('msg') ?? '')
          : null
    const enter = location
      ? async (signal: AbortSignal) => {
          const entry = await resolveRoomEntry(location, explicit, (id, firstUnread) =>
            readRoomHistory(store, id ? { direction: 'around', value: id } : null, signal, {
              firstUnread,
            }),
          )
          signal.throwIfAborted()
          explicit = null
          return entry
        }
      : undefined
    void observeRoom(store, signal, enter).catch(() => {
      if (!signal.aborted) store.clear('error')
    })
    return () => {
      active.current = null
      controller.abort()
    }
  }, [store, attempt, roomId, assignmentId, locationScope])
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
  async function submitReceipt(command: RoomCommand, id: string) {
    const scope = signal()
    const epoch = store.getSnapshot().resetGeneration
    const receipt = await submitRoomCommand(roomId, command, id, scope)
    scope.throwIfAborted()
    if (store.getSnapshot().resetGeneration !== epoch)
      throw new DOMException('Room visibility changed', 'AbortError')
    return receipt
  }
  async function submit(command: RoomCommand, id: string) {
    await submitReceipt(command, id)
  }
  const answerWait: RoomAnswerHandler = async (item, answer, key) => {
    if (
      !item.assignmentId ||
      !item.answer ||
      item.kind !== 'wait' ||
      (assignmentId !== null && item.assignmentId !== assignmentId)
    )
      throw new DOMException('The wait is no longer actionable', 'AbortError')
    await submit(
      {
        operation: 'room_answer',
        waitId: item.id,
        assignmentId: item.assignmentId,
        answerToken: item.answer.answerToken,
        answer,
      },
      key,
    )
  }
  async function inspectWait(item: RoomTimelineItem, widgetSignal: AbortSignal) {
    const initial = store.getSnapshot()
    const authorized = () =>
      store
        .getSnapshot()
        .items.some(
          (wait) =>
            wait.id === item.id &&
            wait.assignmentId === item.assignmentId &&
            wait.version === item.version &&
            wait.canDecide &&
            wait.status === 'pending',
        )
    if (!item.assignmentId || !authorized()) return null
    const scoped = AbortSignal.any([signal(), widgetSignal])
    const result = await loadRoomInlineWait(
      roomId,
      item.assignmentId,
      item.id,
      item.version,
      scoped,
    )
    scoped.throwIfAborted()
    return initial.resetGeneration === store.getSnapshot().resetGeneration && authorized()
      ? result
      : null
  }
  return {
    state,
    retry,
    submitReceipt,
    submit,
    answerWait,
    inspectWait,
    loadOlder: () => loadOlderRoomMessages(store, signal()),
    loadNewer: () => loadOlderRoomMessages(store, signal(), 'after'),
  }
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

function ObservedAssignment({
  roomId,
  assignment: summary,
  assignmentId,
  onClose,
  onOpenFile,
}: {
  roomId: string
  assignment?: RoomTimelineAssignment
  assignmentId: string
  onClose: () => void
  onOpenFile: (id: string) => void
}) {
  const location = useRoomPanelLocation()
  const { state, submit, retry, answerWait } = useRoomObservation(roomId, assignmentId)
  const t = useTranslations('roomThread')
  const assignment =
    summary ?? state.assignments.find((a) => a.id === assignmentId && a.detailAllowed)
  if (!assignment)
    return (
      <DialogShell
        open
        onOpenChange={(open) => {
          if (!open) onClose()
        }}
      >
        <DialogShell.Header title={t('work')} />
        <DialogShell.Body>
          <ObservationStatus
            status={state.status === 'ready' ? 'denied' : state.status}
            retry={retry}
          />
        </DialogShell.Body>
      </DialogShell>
    )
  return (
    <RoomAssignmentDetail
      roomId={roomId}
      assignment={assignment}
      state={state}
      receipt={
        location.notice && location.item && location.message && location.assignment === assignmentId
          ? { notice: location.notice, item: location.item, message: location.message }
          : undefined
      }
      onClose={onClose}
      onOpenFile={onOpenFile}
      onRefresh={retry}
      onAnswer={answerWait}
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

interface RoomChatProps {
  room: RoomDetail
  surface?: 'chat' | 'files'
}

export function RoomChat(props: RoomChatProps) {
  const { notice } = useRoomPanelLocation()
  return <ObservedRoom key={props.room.id + '/' + (notice ?? '')} {...props} />
}

function ObservedRoom({ room, surface = 'chat' }: RoomChatProps) {
  const { file } = useRoomPanelLocation()
  const observation = useRoomObservation(
    room.id,
    null,
    surface === 'chat' ? room.location_scope : undefined,
  )
  const status = observation.state.status
  return (
    <RoomFileSelectionProvider
      key={`${room.id}/${surface}/${status === 'denied' || status === 'error' ? 'closed' : 'open'}`}
    >
      <RoomChatSurface room={room} surface={surface} observation={observation} />
      {file && status === 'ready' && (
        <RoomSharedFilePreview
          roomId={room.id}
          versionId={file.versionId}
          resetGeneration={observation.state.resetGeneration}
          onClose={() => changeRoomLayer(room.id, 'panel', null)}
        />
      )}
    </RoomFileSelectionProvider>
  )
}

function RoomChatSurface({
  room,
  surface,
  observation,
}: {
  room: RoomDetail
  surface: 'chat' | 'files'
  observation: ReturnType<typeof useRoomObservation>
}) {
  const { state, retry, submit, submitReceipt, loadOlder, inspectWait, answerWait } = observation
  const canPost =
    room.textCommandsAvailable === true &&
    !room.archived_at &&
    room.permissions.includes('can_post')
  // An accepted deletion invalidates the old timeline. Keep the command's identity in
  // this room session while the new snapshot replaces the row and its action controls.
  const deleteWork = useRoomDeleteWork({
    messages: state.messages,
    assignments: state.assignments,
    participants: state.participants,
    enabled: surface === 'chat' && state.status === 'ready' && canPost,
    refreshing: canPost && (state.status === 'connecting' || state.status === 'retrying'),
    submit,
  })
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
    return <ObservedFiles key={state.resetGeneration} room={room} state={state} />
  return (
    <>
      {reconnecting && <ObservationStatus status={state.status} retry={retry} />}
      <RoomTimeline
        canPost={canPost}
        deleteWork={deleteWork}
        key={state.resetGeneration}
        room={room}
        state={state}
        submit={submit}
        onFollowup={async (assignment, text, key) => {
          const receipt = await submitReceipt(
            { operation: 'room_followup', assignmentId: assignment.id, text },
            key,
          )
          const status = receipt.workStatus
          if (
            receipt.requestId !== assignment.requestId ||
            receipt.taskId !== assignment.taskId ||
            (status !== 'applied' && status !== 'waiting' && status !== 'held')
          )
            throw new Error('Room follow-up receipt does not match the request')
          return status
        }}
        renderInlineWait={(item) =>
          state.status === 'ready' && item.canDecide && item.assignmentId ? (
            <RoomInlineWait
              key={item.id + ':' + item.version}
              roomId={room.id}
              item={item}
              load={(widget) => inspectWait(item, widget)}
              onAnswer={answerWait}
            />
          ) : null
        }
        loadOlder={loadOlder}
        loadNewer={observation.loadNewer}
        renderAssignment={(assignmentId, assignment, onClose, onOpenFile) => (
          <ObservedAssignment
            key={assignmentId}
            assignmentId={assignmentId}
            roomId={room.id}
            assignment={assignment}
            onClose={onClose}
            onOpenFile={onOpenFile}
          />
        )}
      />
    </>
  )
}

function ObservedFiles({
  room,
  state,
}: {
  room: RoomDetail
  state: ReturnType<typeof useRoomObservation>['state']
}) {
  const [assignmentId, setAssignmentId] = useState<string | null>(null)
  const [fileId, setFileId] = useState<string | null>(null)
  const selection = useRoomFileSelection()
  function openAssignment(id: string | null) {
    selection?.close()
    setAssignmentId(id)
  }
  const visible = (id: string) =>
    state.assignments.find((assignment) => assignment.id === id && assignment.detailAllowed)
  const detail = assignmentId ? visible(assignmentId) : undefined
  const render = (assignment: RoomTimelineAssignment) => (
    <ObservedAssignment
      key={assignment.id}
      assignmentId={assignment.id}
      roomId={room.id}
      assignment={assignment}
      onClose={() => openAssignment(null)}
      onOpenFile={setFileId}
    />
  )
  return (
    <>
      <RoomFilesPanel
        roomId={room.id}
        canEdit={!room.archived_at && room.permissions.includes('can_edit_room')}
        resetGeneration={state.resetGeneration}
        canOpenAssignment={(id: string) => Boolean(visible(id))}
        onOpenAssignment={openAssignment}
      />
      {detail ? (
        render(detail)
      ) : (
        <RestoreRoomFileReview
          roomId={room.id}
          assignments={state.assignments}
          generation={state.resetGeneration}
          onRestore={setAssignmentId}
        />
      )}
      {fileId && (
        <RoomSharedFilePreview
          roomId={room.id}
          versionId={fileId}
          resetGeneration={state.resetGeneration}
          onClose={() => setFileId(null)}
        />
      )}
    </>
  )
}
