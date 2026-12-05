import { RoomSnapshotRequired } from './room-types'
import type {
  RoomPage,
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineItem,
  RoomTimelineProgress,
  RoomTimelineMessage,
} from './room-types'

export type {
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineAuthor,
  RoomTimelineItem,
  RoomTimelineProgress,
  RoomTimelineMessage,
} from './room-types'

export interface RoomReadScope {
  readonly threadId?: string
  readonly roomId: string
  readonly assignmentId: string | null
}

export type RoomReadStatus = 'connecting' | 'ready' | 'retrying' | 'denied' | 'error'

export interface RoomTimelineState {
  readonly messages: readonly RoomTimelineMessage[]
  readonly assignments: readonly RoomTimelineAssignment[]
  readonly items: readonly RoomTimelineItem[]
  readonly progress: readonly RoomTimelineProgress[]
  readonly participants: readonly RoomRosterEntry[]
  readonly cursor: string | null
  readonly afterCursor?: string | null
  readonly entryAnchor?: { id: string; offset: number }
  readonly entryMissing?: boolean
  readonly firstUnreadId?: string
  readonly nextCursor: string | null
  readonly status: RoomReadStatus
  readonly resetGeneration: number
  readonly resetReason?: 'snapshot-required'
}

export type RoomChange =
  | { kind: 'message'; data: RoomTimelineMessage }
  | { kind: 'assignment'; data: RoomTimelineAssignment }
  | { kind: 'item'; data: RoomTimelineItem }
  | { kind: 'progress'; data: RoomTimelineProgress }

function empty(resetGeneration: number, status: RoomReadStatus): RoomTimelineState {
  return {
    messages: [],
    assignments: [],
    items: [],
    progress: [],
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
  private readonly liveTail = new Map<string, RoomTimelineMessage>()
  private readonly retiredProgressIds = new Set<string>()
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

  clear(status: RoomReadStatus, reason?: RoomTimelineState['resetReason']): void {
    this.liveTail.clear()
    this.retiredProgressIds.clear()
    const next = empty(this.state.resetGeneration + 1, status)
    this.publish(reason ? { ...next, resetReason: reason } : next)
  }

  replace(
    page: RoomPage,
    entry?: { anchor?: { id: string; offset: number }; missing?: boolean },
  ): void {
    this.liveTail.clear()
    this.retiredProgressIds.clear()
    this.publish({
      progress: this.projectProgress([], page.progress, page),
      messages: page.messages,
      assignments: page.assignments,
      items: page.items,
      participants: page.participants,
      cursor: page.cursor,
      afterCursor: page.afterCursor,
      firstUnreadId: page.firstUnreadId,
      entryAnchor: entry?.anchor,
      entryMissing: entry?.missing,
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

  append(page: RoomPage): void {
    const current = this.state
    let messages = applyVersions(current.messages, page.messages)
    const updates: RoomTimelineMessage[] = []
    for (const historical of page.messages) {
      const latest = this.liveTail.get(historical.id)
      if (latest) {
        updates.push(latest)
        this.liveTail.delete(historical.id)
      }
    }
    if (!page.afterCursor) {
      updates.push(...this.liveTail.values())
      this.liveTail.clear()
    }
    messages = applyVersions(messages, updates)
    this.publish({
      ...current,
      messages,
      assignments: applyVersions(current.assignments, page.assignments),
      items: applyVersions(current.items, page.items),
      afterCursor: page.afterCursor,
    })
  }

  /** A retired stream keeps only its public ID. No old prefix survives a final response or a new attempt. */
  private projectProgress(
    current: readonly RoomTimelineProgress[],
    updates: readonly RoomTimelineProgress[],
    projection: Pick<RoomTimelineState, 'assignments' | 'messages' | 'items'>,
  ): readonly RoomTimelineProgress[] {
    if (!current.length && !updates.length) return current
    const id = this.assignmentId
    for (const entry of updates) {
      if (!id || entry.assignmentId !== id) throw new RoomSnapshotRequired()
    }
    const canShow =
      id &&
      projection.assignments.some(
        (a) => a.id === id && a.status === 'running' && a.detailAllowed,
      ) &&
      !projection.messages.some((message) => message.assignmentId === id) &&
      !projection.items.some((item) => item.assignmentId === id && item.kind === 'result')
    if (!canShow) {
      for (const entry of [...current, ...updates]) this.retiredProgressIds.add(entry.id)
      return []
    }
    let active = current[0]
    const newlyRetired = new Set<string>()
    for (const entry of updates) {
      if (this.retiredProgressIds.has(entry.id) || newlyRetired.has(entry.id)) continue
      if (active?.id === entry.id) {
        if (entry.version === active.version && entry.text !== active.text)
          throw new RoomSnapshotRequired()
        if (entry.version <= active.version) continue
      } else if (active) {
        newlyRetired.add(active.id)
      }
      active = entry
    }
    for (const retired of newlyRetired) this.retiredProgressIds.add(retired)
    return active === current[0] ? current : [active]
  }

  /** All domain frames and the final opaque cursor become visible in one notification. */
  apply(changes: readonly RoomChange[], cursor: string): void {
    const current = this.state
    const existing = new Set(current.messages.map((message) => message.id))
    const updates: RoomTimelineMessage[] = []
    for (const change of changes) {
      if (change.kind !== 'message') continue
      const row = change.data
      if (!current.afterCursor || existing.has(row.id)) updates.push(row)
      else if ((this.liveTail.get(row.id)?.version ?? 0) < row.version)
        this.liveTail.set(row.id, row)
    }
    const messages = applyVersions(current.messages, updates)
    const assignments = applyVersions(
      current.assignments,
      changes.filter((c) => c.kind === 'assignment').map((c) => c.data),
    )
    const items = applyVersions(
      current.items,
      changes.filter((c) => c.kind === 'item').map((c) => c.data),
    )
    const progress = this.projectProgress(
      current.progress,
      changes.filter((c) => c.kind === 'progress').map((c) => c.data),
      { messages, assignments, items },
    )
    this.publish({
      ...current,
      messages,
      assignments,
      items,
      progress,
      status: 'ready',
      cursor,
    })
  }
}
