import type { BaseEvent } from '@ag-ui/core'
import { z } from 'zod'
import { isRoomAuthorAvatarRef } from './room-avatar-ref'
import type { RoomChange, RoomReadScope, RoomTimelineState, RoomTimelineStore } from './room-store'
import {
  RoomServerSnapshotRequired,
  RoomSnapshotRequired,
  roomAssignment,
  roomCursor,
  roomItem,
  roomMessage,
  roomPage,
  roomProgress,
  roomScope,
  type RoomPage,
  type RoomRosterEntry,
  type RoomTimelineAuthor,
  type RoomTimelineMessage,
  type RoomTimelineItem,
} from './room-types'

export { RoomSnapshotRequired } from './room-types'
export class RoomReadDenied extends Error {}

const open = z.object({ threadId: z.guid(), runId: z.string() })
const success = z.object({ type: z.literal('success') })
const messageEvent = roomScope.extend({ message: roomMessage })
const itemEvent = roomScope.extend({ item: roomItem })
const committed = roomScope.extend({ cursor: roomCursor })
const assignmentEvent = z.object({
  messageId: z.guid(),
  activityType: z.literal('moldy.room.assignment'),
  content: roomAssignment,
})
const progressEvent = z.strictObject({
  type: z.literal('ACTIVITY_SNAPSHOT'),
  messageId: z.guid(),
  activityType: z.literal('moldy.room.progress'),
  content: roomProgress,
})
const startedText = z.object({ messageId: z.guid(), role: z.enum(['user', 'assistant']) })
const textContent = z.object({ messageId: z.guid(), delta: z.string() })
const textEnd = z.object({ messageId: z.guid() })

function requireMatch(condition: unknown): asserts condition {
  if (!condition) throw new RoomSnapshotRequired('Invalid room observation.')
}

function checkScope(store: RoomReadScope, value: { roomId: string; assignmentId: string | null }) {
  requireMatch(value.roomId === store.roomId && value.assignmentId === store.assignmentId)
}

function checkAuthor(roomId: string, author: RoomTimelineAuthor | RoomRosterEntry) {
  if (author.avatarRef !== undefined) {
    requireMatch(author.id && (author.kind === 'agent' || author.kind === 'user'))
    requireMatch(isRoomAuthorAvatarRef(roomId, author.kind, author.id, author.avatarRef))
  }
}

function checkMessage(roomId: string, message: RoomTimelineMessage) {
  checkAuthor(roomId, message.author)
  for (const mention of message.mentions) checkAuthor(roomId, mention)
}

function checkItem(store: RoomReadScope, item: RoomTimelineItem) {
  if (!store.assignmentId && item.kind === 'wait') requireMatch(item.body === null)
  requireMatch(!store.assignmentId || item.assignmentId === store.assignmentId)
  if (item.answer || item.approval)
    requireMatch(store.assignmentId && store.assignmentId === item.assignmentId)
}

export function readRoomPage(store: RoomReadScope, input: unknown): RoomPage {
  const page = roomPage.parse(input)
  checkScope(store, page)
  requireMatch(store.threadId === page.threadId)
  if (page.firstUnreadId)
    requireMatch(page.messages.some((m) => m.id === page.firstUnreadId && !m.author.isSelf))
  for (const author of page.participants) checkAuthor(store.roomId, author)
  for (const message of page.messages) {
    requireMatch(!store.threadId || store.threadId === message.threadId)
    checkMessage(store.roomId, message)
  }
  if (page.readWindow) {
    const eligible = new Set(
      page.messages
        .filter((m) => !m.author.isSelf && (m.state === 'posted' || m.state === 'edited'))
        .map((m) => m.id),
    )
    requireMatch(
      !store.assignmentId && Object.keys(page.readWindow.rows).every((id) => eligible.has(id)),
    )
  }
  for (const assignment of page.assignments) {
    requireMatch(!store.assignmentId || assignment.id === store.assignmentId)
    checkAuthor(store.roomId, assignment.assignee)
    for (const exchange of assignment.peerExchanges ?? [])
      checkAuthor(store.roomId, exchange.recipient)
  }
  for (const item of page.items) checkItem(store, item)
  for (const progress of page.progress)
    requireMatch(store.assignmentId && progress.assignmentId === store.assignmentId)
  return page
}

interface StagedText {
  readonly body: string
  readonly role: 'user' | 'assistant'
  open: boolean
  closed: boolean
  offset: number
}

export interface RoomLiveObservation {
  /** The subscription was admitted. A quiet room may never produce a live event. */
  onLiveReady?(): void
  onLiveCommit(previous: RoomTimelineState, changes: readonly RoomChange[]): void
}

/** One instance per HTTP stream. A disconnect drops the unfinished journal bundle. */
export class RoomObservation {
  private runId: string | null = null
  private ended = false
  private live = false
  private changes: RoomChange[] = []
  private readonly text = new Map<string, StagedText>()
  constructor(
    private readonly store: RoomTimelineStore,
    private readonly observation?: RoomLiveObservation,
  ) {}

  accept(event: BaseEvent): void {
    requireMatch(!this.ended && !event.subagentRunId)
    if (event.type === 'RUN_ERROR') {
      if (event.code === 'AG_UI_READ_DENIED') throw new RoomReadDenied()
      if (event.code === 'AG_UI_SNAPSHOT_REQUIRED') throw new RoomServerSnapshotRequired()
      // The AG-UI SSE decoder emits a local RUN_ERROR for a browser-aborted response body.
      if (
        event.code === 'abort' &&
        event.rawEvent instanceof DOMException &&
        event.rawEvent.name === 'AbortError'
      )
        throw event.rawEvent
      throw new RoomSnapshotRequired()
    }
    if (event.type === 'RUN_STARTED') {
      const run = open.parse(event)
      const prefix = 'mroom1:subscribe:'
      requireMatch(
        !this.runId && run.threadId === this.store.roomId && run.runId.startsWith(prefix),
      )
      requireMatch(z.guid().safeParse(run.runId.slice(prefix.length)).success)
      this.runId = run.runId
      this.store.setStatus('ready')
      this.observation?.onLiveReady?.()
      return
    }
    requireMatch(this.runId)
    switch (event.type) {
      case 'RUN_FINISHED': {
        const run = open.parse(event)
        requireMatch(run.threadId === this.store.roomId && run.runId === this.runId)
        requireMatch(
          (event.outcome === undefined || success.safeParse(event.outcome).success) &&
            !this.changes.length,
        )
        this.ended = true
        return
      }
      case 'CUSTOM':
        this.custom(event.name, event.value)
        return
      case 'ACTIVITY_SNAPSHOT': {
        if (event.activityType === 'moldy.room.progress') {
          const { content, messageId } = progressEvent.parse(event)
          requireMatch(
            this.store.assignmentId &&
              content.assignmentId === this.store.assignmentId &&
              content.id === messageId,
          )
          this.changes.push({ kind: 'progress', data: content })
          return
        }
        const { content, messageId } = assignmentEvent.parse(event)
        requireMatch(
          content.id === messageId &&
            (!this.store.assignmentId || this.store.assignmentId === content.id),
        )
        checkAuthor(this.store.roomId, content.assignee)
        for (const exchange of content.peerExchanges ?? [])
          checkAuthor(this.store.roomId, exchange.recipient)
        this.changes.push({ kind: 'assignment', data: content })
        return
      }
      case 'TEXT_MESSAGE_START': {
        const { messageId, role } = startedText.parse(event)
        const message = this.text.get(messageId)
        requireMatch(message && message.role === role && !message.open && !message.closed)
        message.open = true
        return
      }
      case 'TEXT_MESSAGE_CONTENT': {
        const { messageId, delta } = textContent.parse(event)
        const message = this.text.get(messageId)
        requireMatch(message?.open && message.body.startsWith(delta, message.offset))
        message.offset += delta.length
        return
      }
      case 'TEXT_MESSAGE_END': {
        const { messageId } = textEnd.parse(event)
        const message = this.text.get(messageId)
        requireMatch(message?.open && message.offset === message.body.length)
        message.open = false
        message.closed = true
        return
      }
      default:
        throw new RoomSnapshotRequired()
    }
  }

  private custom(name: unknown, value: unknown): void {
    switch (name) {
      case 'moldy.room.live': {
        requireMatch(this.observation && !this.live && !this.changes.length)
        const scope = roomScope.parse(value)
        checkScope(this.store, scope)
        requireMatch(scope.assignmentId === null)
        this.live = true
        return
      }
      case 'moldy.room.message': {
        const data = messageEvent.parse(value)
        checkScope(this.store, data)
        const { message } = data
        checkMessage(this.store.roomId, message)
        requireMatch(!this.text.has(message.id))
        if (message.body)
          this.text.set(message.id, {
            body: message.body,
            role: message.assignmentId ? 'assistant' : 'user',
            offset: 0,
            open: false,
            closed: false,
          })
        this.changes.push({ kind: 'message', data: message })
        return
      }
      case 'moldy.room.item': {
        const data = itemEvent.parse(value)
        checkScope(this.store, data)
        checkItem(this.store, data.item)
        this.changes.push({ kind: 'item', data: data.item })
        return
      }
      case 'moldy.room.cursor': {
        const data = committed.parse(value)
        checkScope(this.store, data)
        for (const message of this.text.values()) requireMatch(message.closed)
        const previous = this.store.getSnapshot()
        this.store.apply(this.changes, data.cursor)
        if (this.live) this.observation?.onLiveCommit(previous, this.changes)
        this.changes = []
        this.text.clear()
        return
      }
      default:
        throw new RoomSnapshotRequired()
    }
  }
}
