'use client'

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useExternalStoreRuntime, type ThreadMessageLike } from '@assistant-ui/react'
import { ChevronDownIcon, UsersRoundIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { changeRoomLayer, useRoomPanelLocation } from '@/features/rooms/room-panel-navigation'
import { RoomAgentHistory } from '../room/room-agent-history'
import { RoomWorkPanel, RoomProposalPanel } from '../room/room-work-panel'
import { useRoomPanelReturn } from '@/features/rooms/use-room-panel-return'
import { RoomThreadPanel } from '../room/room-thread-panel'
import {
  RestoreRoomFileReview,
  useRoomFileSelection,
} from '@/features/rooms/components/room-file-selection'
import { RoomSharedFilePreview } from '@/features/rooms/components/room-files-preview'
import type { RoomTimelineState } from '@/lib/ag-ui/room-store'
import type {
  RoomCommand,
  RoomTimelineAssignment,
  RoomTimelineMessage,
} from '@/lib/ag-ui/room-types'
import { useRoomFileVersions } from '@/lib/hooks/use-room-files'
import type { RoomDetail } from '@/lib/types/room'
import { MoldyChatView } from '../moldy-chat-view'
import { RoomAuthor } from '../room/room-author'
import { useRoomParticipantLabel } from '../room/room-author-label'
import { roomReplyRouting } from '../room/room-composer-routing'
import { RoomComposer } from '../room/room-composer'
import type { RoomComposerHandle, RoomPostDraft } from '../room/room-composer-types'
import type { useRoomDeleteWork } from '../room/room-delete-work'
import { useRoomMessageWindow } from '../room/room-message-window'
import { useRoomViewRestore } from '../room/room-view-restore'
import { useRoomReadVisibility } from '../room/room-read-visibility'
import { RoomMessageRow, type RoomMessageRowProps } from '../room/room-rows'

interface TimelineProps {
  canPost: boolean
  deleteWork: ReturnType<typeof useRoomDeleteWork>
  room: RoomDetail
  state: RoomTimelineState
  submit: (command: RoomCommand, clientRequestId: string) => Promise<void>
  onFollowup: NonNullable<RoomMessageRowProps['onFollowup']>
  renderInlineWait: NonNullable<RoomMessageRowProps['renderInlineWait']>
  loadOlder: () => Promise<void>
  loadNewer: () => Promise<void>
  renderAssignment: (
    assignmentId: string,
    assignment: RoomTimelineAssignment | undefined,
    close: () => void,
    openFile: (id: string) => void,
  ) => ReactNode
}

function threadMessage(message: RoomTimelineMessage): ThreadMessageLike {
  return {
    id: message.id,
    role: message.author.kind === 'user' ? 'user' : 'assistant',
    content: message.body ?? '',
    createdAt: new Date(message.createdAt),
    metadata: { custom: { moldyAuthor: message.author } },
  }
}

// A shared timeline accepts only server-admitted projections. The ordinary
// assistant-ui append action has neither a room command ID nor recipients.
async function rejectUnscopedAppend() {
  throw new Error('Room posts require a structured room command')
}

export function RoomTimeline({
  canPost,
  deleteWork,
  room,
  state,
  submit,
  onFollowup,
  renderInlineWait,
  loadOlder,
  loadNewer,
  renderAssignment,
}: TimelineProps) {
  const t = useTranslations('roomChat')
  const label = useRoomParticipantLabel()
  const root = useRef<HTMLDivElement>(null)
  useRoomViewRestore(root, room.location_scope, state.entryAnchor)
  const [loadingNewer, setLoadingNewer] = useState(false)
  const [newerFailed, setNewerFailed] = useState(false)
  const navigation = useTranslations('roomThread')
  const work = useTranslations('roomWork')
  useRoomReadVisibility(root, room.id, state.cursor, state.status === 'ready')
  const windowed = useRoomMessageWindow(state.messages, root)
  const composer = useRef<RoomComposerHandle>(null)
  const [replyId, setReplyId] = useState<string | null>(null)
  useRoomPanelReturn(room.id, room.location_scope, state.status === 'ready')
  const location = useRoomPanelLocation()
  const assignmentId = location.assignment
  const opener = useRef<HTMLElement | null>(null)
  const panelRegion = useRef<HTMLDivElement>(null)
  const setAssignmentId = useCallback(
    (id: string | null) => changeRoomLayer(room.id, 'panel', id ? 'assignment:' + id : null),
    [room.id],
  )
  function openThread(id: string) {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    changeRoomLayer(room.id, 'thread', id)
  }
  useEffect(() => {
    if (location.thread) {
      panelRegion.current?.querySelector<HTMLElement>('button')?.focus({ preventScroll: true })
      return
    }
    const button = opener.current
    if (!button?.isConnected) return
    opener.current = null
    button.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    button.focus({ preventScroll: true })
  }, [location.thread])
  const fileSelection = useRoomFileSelection()
  function openAssignment(id: string | null) {
    fileSelection?.close()
    setAssignmentId(id)
  }
  const [fileId, setFileId] = useState<string | null>(null)
  const canRequest = canPost && room.permissions.includes('can_request')
  const files = useRoomFileVersions(room.id, canPost, state.resetGeneration)
  const messageById = useMemo(() => new Map(state.messages.map((m) => [m.id, m])), [state.messages])
  const runtime = useExternalStoreRuntime({
    messages: windowed.rows,
    convertMessage: threadMessage,
    isRunning: false,
    onNew: rejectUnscopedAppend,
  })
  const choices = state.participants.map((p) => ({
    id: p.id,
    kind: p.kind,
    label: label(p, state.participants),
    avatarUrl: p.avatarRef,
    avatarInitials: p.avatarInitials,
    avatarColor: p.avatarColor,
    canSelect: p.kind === 'agent' ? p.canRequest && canRequest : p.canMention,
  }))
  function mention(id: string, kind: 'agent' | 'user') {
    const choice = choices.find((p) => p.id === id && p.kind === kind)
    if (choice?.canSelect) composer.current?.mention(choice)
  }
  function focusMessage(id: string) {
    if (!messageById.has(id)) return
    const el = root.current?.querySelector<HTMLElement>(
      `[data-moldy-message-id="${CSS.escape(id)}"]`,
    )
    el?.scrollIntoView({ block: 'nearest' })
    el?.focus({ preventScroll: true })
  }
  function reply(message: RoomTimelineMessage) {
    setReplyId(message.id)
    composer.current?.focus()
  }
  async function post({ clientRequestId, replyToMessageId, ...draft }: RoomPostDraft) {
    await submit(
      { operation: 'room_post', ...draft, ...(replyToMessageId && { replyToMessageId }) },
      clientRequestId,
    )
    if (draft.requestAgent) changeRoomLayer(room.id, 'panel', 'work')
  }
  const source = replyId ? messageById.get(replyId) : undefined
  const replyTarget =
    source && (source.state === 'posted' || source.state === 'edited')
      ? {
          id: source.id,
          routing: roomReplyRouting(source, canRequest ? state.assignments : []),
          label: label(source.author, state.participants),
          excerpt: source.body?.slice(0, 100),
        }
      : null
  const lostReply = replyId !== null && !replyTarget
  const assignment = state.assignments.find((a) => a.id === assignmentId && a.detailAllowed)
  const people = state.participants.filter((p) => p.kind === 'user').length
  return (
    <div className="@container h-96 max-h-svh min-w-0 md:h-128 xl:h-160">
      <div className="flex h-full min-h-0 min-w-0 gap-2">
        <div
          ref={root}
          className={
            location.thread
              ? 'moldy-panel hidden min-h-0 min-w-0 flex-1 flex-col @3xl:flex'
              : 'moldy-panel flex min-h-0 min-w-0 flex-1 flex-col'
          }
        >
          {state.entryMissing && <p role="status">{navigation('missingMessage')}</p>}
          <MoldyChatView
            preset="room"
            runtime={runtime}
            threadProps={{
              transcriptLabel: t('timeline'),
              roomLatestMessageId:
                state.afterCursor || windowed.after ? undefined : windowed.rows.at(-1)?.id,
              roomEntryAnchored: Boolean(state.entryAnchor),
              ...((state.nextCursor || windowed.before) && {
                loadOlderHistory: async () => {
                  try {
                    windowed.shift('before')
                    if (!windowed.before) await loadOlder()
                    return true
                  } catch {
                    return false
                  }
                },
              }),
              emptyContent: (
                <p className="m-auto px-4 py-8 text-center text-sm text-muted-foreground">
                  {t('empty')}
                </p>
              ),
              threadHeader: (
                <>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => changeRoomLayer(room.id, 'panel', 'work')}
                  >
                    {work('title')}
                  </Button>
                  <details className="border-b">
                    <summary
                      data-room-action="roster"
                      aria-label={t('roster')}
                      className="flex cursor-pointer items-center gap-2 px-4 py-3 text-sm"
                    >
                      <UsersRoundIcon aria-hidden="true" className="size-4 text-muted-foreground" />
                      <span data-room-count="user">{t('people', { count: people })}</span>
                      <span aria-hidden="true" className="text-muted-foreground">
                        ·
                      </span>
                      <span data-room-count="agent">
                        {t('agents', { count: state.participants.length - people })}
                      </span>
                      <ChevronDownIcon
                        aria-hidden="true"
                        className="ml-auto size-4 text-muted-foreground"
                      />
                    </summary>
                    <ul
                      aria-label={t('roster')}
                      className="flex max-h-40 flex-wrap gap-x-4 gap-y-2 overflow-auto px-4 pb-3"
                    >
                      {state.participants.map((p) => (
                        <li
                          key={p.kind + p.id}
                          data-room-participant-id={p.id}
                          data-room-participant-kind={p.kind}
                        >
                          <RoomAuthor
                            roomId={room.id}
                            author={p}
                            participant={p}
                            participants={state.participants}
                            onMention={canPost ? mention : undefined}
                          />
                        </li>
                      ))}
                    </ul>
                  </details>
                </>
              ),
              renderRoomMessage: (id) => {
                const message = messageById.get(id)
                if (!message) return null
                const target = { messageId: id, expectedVersion: message.version }
                return (
                  <>
                    {state.firstUnreadId === id && (
                      <div
                        role="separator"
                        aria-label={navigation('firstUnread')}
                        className="border-t text-sm text-muted-foreground"
                      >
                        {navigation('firstUnread')}
                      </div>
                    )}
                    <RoomMessageRow
                      roomId={room.id}
                      message={message}
                      participants={state.participants}
                      assignments={state.assignments}
                      items={state.items}
                      replyTarget={
                        message.replyToId ? messageById.get(message.replyToId) : undefined
                      }
                      onReply={canPost ? reply : undefined}
                      onMention={canPost ? mention : undefined}
                      onJumpMessage={focusMessage}
                      onOpenThread={openThread}
                      onOpenAssignment={openAssignment}
                      onHandoff={canRequest ? submit : undefined}
                      onOpenFile={setFileId}
                      onEdit={
                        canPost
                          ? (_, text, key) =>
                              submit({ operation: 'room_edit', ...target, text }, key)
                          : undefined
                      }
                      onDelete={canPost ? deleteWork.removeMessage : undefined}
                      renderInlineWait={renderInlineWait}
                      onHide={
                        canPost
                          ? (_, reason, key) =>
                              submit({ operation: 'room_hide', ...target, reason }, key)
                          : undefined
                      }
                      onCancelAssignment={
                        canPost
                          ? (a, key) =>
                              submit({ operation: 'room_cancel', assignmentId: a.id }, key)
                          : undefined
                      }
                      onFollowup={canRequest ? onFollowup : undefined}
                      onRequestAgain={
                        canRequest
                          ? (a, key) =>
                              submit(
                                { operation: 'room_retry', ...target, assignmentId: a.id },
                                key,
                              )
                          : undefined
                      }
                    />
                  </>
                )
              },
              composer: canPost ? (
                <>
                  {lostReply && (
                    <div
                      role="status"
                      className="flex items-center gap-2 border-t px-4 py-2 text-sm"
                    >
                      {t('replyUnavailable')}
                      <Button size="sm" variant="ghost" onClick={() => setReplyId(null)}>
                        {t('removeReply')}
                      </Button>
                    </div>
                  )}
                  <RoomComposer
                    ref={composer}
                    roomId={room.id}
                    canRequest={canRequest}
                    connected={state.status === 'ready' && !lostReply}
                    onPost={post}
                    onFollowup={canRequest ? onFollowup : undefined}
                    instructionFileVersionIds={room.instruction_file_version_ids}
                    participants={choices}
                    replyTo={replyTarget}
                    onClearReply={() => setReplyId(null)}
                    files={files.data?.items.map((f) => ({
                      versionId: f.id,
                      label: t('fileVersion', { name: f.name, version: f.version }),
                    }))}
                  />
                </>
              ) : (
                <p className="border-t px-4 py-3 text-sm text-muted-foreground">{t('readOnly')}</p>
              ),
            }}
          />
          {(state.afterCursor || windowed.after) && (
            <Button
              size="sm"
              variant="outline"
              disabled={loadingNewer}
              onClick={async () => {
                setLoadingNewer(true)
                setNewerFailed(false)
                try {
                  windowed.shift('after')
                  if (!windowed.after) await loadNewer()
                } catch {
                  setNewerFailed(true)
                } finally {
                  setLoadingNewer(false)
                }
              }}
            >
              {navigation('newer')}
            </Button>
          )}
          {newerFailed && <p role="status">{navigation('unavailable')}</p>}
        </div>
        {location.thread && (
          <div ref={panelRegion} className="h-full min-w-0 flex-1">
            <RoomThreadPanel
              key={location.thread + '/' + (location.message ?? '')}
              roomId={room.id}
              threadId={location.thread}
              anchor={location.message}
              notice={location.item ? null : location.notice}
              locationScope={room.location_scope}
              live={state}
              canPost={canPost}
              close={() => changeRoomLayer(room.id, 'thread', null)}
              assignment={openAssignment}
              onHandoff={canRequest ? submit : undefined}
              openFile={setFileId}
              composer={(target, work, reset) =>
                canPost ? (
                  <RoomComposer
                    roomId={room.id}
                    participants={choices}
                    connected={state.status === 'ready'}
                    canRequest={canRequest}
                    instructionFileVersionIds={room.instruction_file_version_ids}
                    onPost={post}
                    onFollowup={canRequest ? onFollowup : undefined}
                    replyTo={{
                      id: target.id,
                      label: label(target.author, state.participants),
                      excerpt: target.body?.slice(0, 100),
                      routing: roomReplyRouting(target, canRequest ? work : []),
                    }}
                    onClearReply={reset}
                    fixedThreadRoot={target.id === location.thread}
                    files={files.data?.items.map((f) => ({
                      versionId: f.id,
                      label: t('fileVersion', { name: f.name, version: f.version }),
                    }))}
                  />
                ) : null
              }
            />
          </div>
        )}
      </div>
      {deleteWork.prompt}
      {location.agent && (
        <RoomAgentHistory
          key={location.agent}
          roomId={room.id}
          agentId={location.agent}
          participants={state.participants}
          onFile={setFileId}
          close={() => changeRoomLayer(room.id, 'panel', null)}
        />
      )}
      {location.work && location.item && location.message && location.notice ? (
        <RoomProposalPanel
          roomId={room.id}
          participants={state.participants}
          submit={submit}
          receipt={{ item: location.item, message: location.message, notice: location.notice }}
          close={() => changeRoomLayer(room.id, 'panel', null)}
        />
      ) : (
        location.work && (
          <RoomWorkPanel
            roomId={room.id}
            participants={state.participants}
            submit={submit}
            close={() => changeRoomLayer(room.id, 'panel', null)}
          />
        )
      )}
      {assignmentId ? (
        renderAssignment(assignmentId, assignment, () => openAssignment(null), setFileId)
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
    </div>
  )
}
