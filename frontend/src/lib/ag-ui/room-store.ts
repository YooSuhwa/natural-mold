import type {
  RoomPage,
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineItem,
  RoomTimelineMessage,
} from './room-types'

export type {
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineAuthor,
  RoomTimelineItem,
  RoomTimelineMessage,
} from './room-types'

export type RoomReadStatus = 'connecting' | 'ready' | 'retrying' | 'denied' | 'error'

export interface RoomTimelineState {
  readonly messages: readonly RoomTimelineMessage[]
  readonly assignments: readonly RoomTimelineAssignment[]
  readonly items: readonly RoomTimelineItem[]
  readonly participants: readonly RoomRosterEntry[]
  readonly cursor: string | null
  readonly nextCursor: string | null
  readonly status: RoomReadStatus
  readonly resetGeneration: number
}

export type RoomChange =
  | { kind: 'message'; data: RoomTimelineMessage }
  | { kind: 'assignment'; data: RoomTimelineAssignment }
  | { kind: 'item'; data: RoomTimelineItem }

function empty(resetGeneration: number, status: RoomReadStatus): RoomTimelineState {
  return {
    messages: [],
    assignments: [],
    items: [],
    participants: [],
    cursor: null,
    nextCursor: null,
    status,
    resetGeneration,
  }
}

/** Upserts keep the original position on edits, replay, and overlapping pages. */
function applyVersions<T extends { id: string; version: number }>(
  current: readonly T[],
  updates: readonly T[],
): readonly T[] {
  if (!updates.length) return current
  const indexed = new Map(current.map((value) => [value.id, value]))
  for (const value of updates) {
    const previous = indexed.get(value.id)
    if (!previous || previous.version < value.version) indexed.set(value.id, value)
  }
  return Array.from(indexed.values())
}

/** Scoped to one mounted room or one expanded assignment, with no draft persistence. */
export class RoomTimelineStore {
  private state = empty(0, 'connecting')
  private readonly listeners = new Set<() => void>()
  constructor(
    readonly roomId: string,
    readonly assignmentId: string | null = null,
  ) {}

  readonly getSnapshot = () => this.state
  readonly subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  private publish(state: RoomTimelineState): void {
    this.state = state
    for (const listener of this.listeners) listener()
  }

  setStatus(status: RoomReadStatus): void {
    if (this.state.status !== status) this.publish({ ...this.state, status })
  }

  clear(status: RoomReadStatus): void {
    this.publish(empty(this.state.resetGeneration + 1, status))
  }

  replace(page: RoomPage): void {
    this.publish({
      messages: page.messages,
      assignments: page.assignments,
      items: page.items,
      participants: page.participants,
      cursor: page.cursor,
      nextCursor: page.nextCursor,
      status: 'ready',
      resetGeneration: this.state.resetGeneration,
    })
  }

  prepend(page: RoomPage): void {
    const current = this.state
    const ids = new Set(current.messages.map((message) => message.id))
    this.publish({
      ...current,
      messages: [...page.messages.filter((message) => !ids.has(message.id)), ...current.messages],
      assignments: applyVersions(current.assignments, page.assignments),
      items: applyVersions(current.items, page.items),
      nextCursor: page.nextCursor,
    })
  }

  /** All domain frames and the final opaque cursor become visible in one notification. */
  apply(changes: readonly RoomChange[], cursor: string): void {
    const current = this.state
    this.publish({
      ...current,
      messages: applyVersions(
        current.messages,
        changes.filter((c) => c.kind === 'message').map((c) => c.data),
      ),
      assignments: applyVersions(
        current.assignments,
        changes.filter((c) => c.kind === 'assignment').map((c) => c.data),
      ),
      items: applyVersions(
        current.items,
        changes.filter((c) => c.kind === 'item').map((c) => c.data),
      ),
      status: 'ready',
      cursor,
    })
  }
}
