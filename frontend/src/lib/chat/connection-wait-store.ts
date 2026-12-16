import type { ConversationRunInput } from '@/lib/api/conversation-run-inputs'
import { ApiError } from '@/lib/api/errors'
import {
  toolConnectionWaitsApi,
  type ToolConnectionWaitsApi,
} from '@/lib/api/tool-connection-waits'
import { readLocalFlag, writeLocalFlag } from '@/lib/browser/local-flag'
import {
  awaitsOtherSlots,
  connectionWaitEnding,
  isActiveConnectionWait,
  returnsConnectionWaitText,
  type ConnectionWait,
  type ConnectionWaitStart,
  type ConnectionWaitStatus,
  type ConnectionWaitUpdate,
  type SnapshotConnectionWait,
} from '@/lib/chat/connection-wait'

export type ConnectionWaitRestore =
  | { readonly kind: 'restored' }
  | { readonly kind: 'textNotRestored'; readonly text: string }

export interface TrackedConnectionWait extends ConnectionWait {
  readonly revision: number
  readonly seenActive: boolean
  readonly restore?: ConnectionWaitRestore | null
  readonly alreadyContinuing?: boolean
  readonly dismissed?: boolean
}

export interface ConnectionWaitCallbacks {
  readonly onEnded: (wait: TrackedConnectionWait) => void
  readonly onGone: (wait: TrackedConnectionWait) => void
  readonly restoreText: (text: string) => ConnectionWaitRestore
}

export interface ConnectionWaitStore {
  readonly conversationId: string
  readonly getSnapshot: () => readonly TrackedConnectionWait[]
  readonly subscribe: (listener: () => void) => () => void
  readonly announce: (start: ConnectionWaitStart) => void
  readonly sync: (waits: readonly SnapshotConnectionWait[]) => void
  readonly refresh: (waitId: string) => Promise<void>
  readonly check: (waitId: string) => Promise<void>
  readonly cancel: (waitId: string) => Promise<TrackedConnectionWait | null>
  readonly dismiss: (waitId: string) => void
  readonly dismissEnded: () => void
  readonly clearNotices: () => void
  readonly observeQueue: (
    items: readonly Pick<ConversationRunInput, 'id' | 'status' | 'connection_wait'>[],
  ) => void
}

type WaitState = Omit<ConnectionWaitUpdate, 'requirements' | 'inputText'>
type WaitDetails = Partial<
  Pick<ConnectionWait, 'sourceRunId' | 'inputId' | 'slots' | 'requirements' | 'inputText'>
>

type Incoming = WaitState &
  WaitDetails & {
    readonly alreadyContinuing?: boolean
  }

function seenKey(waitId: string): string {
  return 'moldy.connectionWait.ended.' + waitId
}

function isGone(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404
}

export function createConnectionWaitStore(
  conversationId: string,
  callbacks: () => ConnectionWaitCallbacks,
  api: ToolConnectionWaitsApi = toolConnectionWaitsApi,
): ConnectionWaitStore {
  let waits: readonly TrackedConnectionWait[] = []
  const listeners = new Set<() => void>()
  const ended = new Set<string>()
  const textReads = new Map<string, 'reading' | 'done'>()
  const reads = new Set<string>()
  const missing = new Set<string>()

  const emit = () => {
    for (const listener of listeners) listener()
  }
  const find = (waitId: string) => waits.find((wait) => wait.waitId === waitId)
  const put = (next: TrackedConnectionWait) => {
    waits = waits.some((wait) => wait.waitId === next.waitId)
      ? waits.map((wait) => (wait.waitId === next.waitId ? next : wait))
      : [...waits, next]
  }

  const dismiss = (waitId: string) => {
    const wait = find(waitId)
    if (!wait || wait.dismissed) return
    writeLocalFlag(seenKey(waitId))
    put({ ...wait, dismissed: true })
    emit()
  }

  const settle = (wait: TrackedConnectionWait) => {
    if (!isActiveConnectionWait(wait) && wait.seenActive && !ended.has(wait.waitId)) {
      ended.add(wait.waitId)
      callbacks().onEnded(wait)
    }
    if (wait.dismissed || wait.restore !== undefined || !returnsConnectionWaitText(wait)) return
    const read = textReads.get(wait.waitId)
    if (!wait.inputText && read === undefined) {
      void readText(wait.waitId)
      return
    }
    if (!wait.inputText && read === 'reading') return
    const restore = wait.inputText ? callbacks().restoreText(wait.inputText) : null
    put({ ...wait, restore })
    emit()
  }

  const readText = async (waitId: string) => {
    textReads.set(waitId, 'reading')
    try {
      apply(await api.get(conversationId, waitId))
    } catch (error) {
      textReads.delete(waitId)
      if (isGone(error)) forget(waitId)
      return
    }
    textReads.set(waitId, 'done')
    const current = find(waitId)
    if (current) settle(current)
  }

  const apply = (incoming: Incoming) => {
    const existing = find(incoming.waitId)
    if (existing && !isActiveConnectionWait(existing) && isActiveConnectionWait(incoming)) return
    const active = isActiveConnectionWait(incoming)
    const checkRequested = incoming.checkRequested || !!existing?.checkRequested
    const moved =
      !existing ||
      existing.status !== incoming.status ||
      existing.lastOutcome !== incoming.lastOutcome ||
      existing.continuation !== incoming.continuation ||
      existing.checkRequested !== checkRequested
    const requirements = incoming.requirements ?? existing?.requirements ?? []
    const inputText =
      incoming.inputText !== undefined ? incoming.inputText : (existing?.inputText ?? null)
    const hidden = existing?.inputText && !inputText
    const next: TrackedConnectionWait = {
      waitId: incoming.waitId,
      targetKind: incoming.targetKind,
      status: incoming.status,
      continuation: incoming.continuation,
      lastOutcome: incoming.lastOutcome,
      continuationRunId: incoming.continuationRunId ?? existing?.continuationRunId ?? null,
      sourceRunId: incoming.sourceRunId ?? existing?.sourceRunId ?? null,
      inputId: incoming.inputId ?? existing?.inputId ?? null,
      requirements,
      inputText,
      checkRequested,
      slots: incoming.slots ?? existing?.slots ?? [],
      revision: existing ? existing.revision + Number(moved) : 0,
      seenActive: (existing?.seenActive ?? false) || active,
      restore: hidden && existing.restore?.kind === 'textNotRestored' ? null : existing?.restore,
      alreadyContinuing: incoming.alreadyContinuing ?? existing?.alreadyContinuing,
      dismissed:
        existing?.dismissed ??
        (connectionWaitEnding(incoming) !== null && readLocalFlag(seenKey(incoming.waitId))),
    }
    const same =
      existing &&
      !moved &&
      next.continuationRunId === existing.continuationRunId &&
      next.sourceRunId === existing.sourceRunId &&
      next.inputId === existing.inputId &&
      next.inputText === existing.inputText &&
      next.alreadyContinuing === existing.alreadyContinuing &&
      JSON.stringify(next.requirements) === JSON.stringify(existing.requirements) &&
      JSON.stringify(next.slots) === JSON.stringify(existing.slots)
    if (!same) {
      put(next)
      emit()
    }
    settle(find(incoming.waitId) ?? next)
  }

  const forget = (waitId: string) => {
    const gone = find(waitId)
    if (!gone) return
    waits = waits.filter((wait) => wait.waitId !== waitId)
    emit()
    callbacks().onGone(gone)
  }

  const refresh = async (waitId: string) => {
    if (reads.has(waitId)) return
    reads.add(waitId)
    try {
      apply(await api.get(conversationId, waitId))
    } catch (error) {
      if (!isGone(error)) return
      missing.add(waitId)
      forget(waitId)
    } finally {
      reads.delete(waitId)
    }
  }

  const store: ConnectionWaitStore = {
    conversationId,
    getSnapshot: () => waits,
    subscribe: (listener) => {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
    announce: ({ waitId, inputId, requirements }) => {
      if (find(waitId)) return
      apply({
        waitId,
        targetKind: 'input',
        status: 'verifying',
        continuation: null,
        lastOutcome: null,
        continuationRunId: null,
        requirements,
        inputText: null,
        checkRequested: false,
        inputId,
      })
    },
    sync: (snapshotWaits) => {
      for (const wait of snapshotWaits) apply(wait)
    },
    refresh,
    check: async (waitId) => {
      try {
        apply(await api.check(conversationId, waitId))
      } catch (error) {
        if (!isGone(error)) throw error
        forget(waitId)
      }
    },
    cancel: async (waitId) => {
      try {
        const result = await api.cancel(conversationId, waitId)
        const continuing = result.status === 'released' && !awaitsOtherSlots(result)
        apply({ ...result, ...(continuing && { alreadyContinuing: true }) })
        return find(waitId) ?? null
      } catch (error) {
        if (!isGone(error)) throw error
        forget(waitId)
        return null
      }
    },
    dismiss,
    dismissEnded: () => {
      for (const wait of waits) {
        if (!wait.dismissed && connectionWaitEnding(wait) !== null) store.dismiss(wait.waitId)
      }
    },
    clearNotices: () => {
      if (!waits.some((wait) => wait.alreadyContinuing)) return
      waits = waits.map((wait) =>
        wait.alreadyContinuing ? { ...wait, alreadyContinuing: false } : wait,
      )
      emit()
    },
    observeQueue: (items) => {
      for (const item of items) {
        const wait = item.connection_wait
        if (item.status !== 'pending' || !wait || !isActiveConnectionWait(wait)) continue
        if (find(wait.wait_id) || missing.has(wait.wait_id)) continue
        apply({
          waitId: wait.wait_id,
          targetKind: 'input',
          status: wait.status as ConnectionWaitStatus,
          continuation: null,
          lastOutcome: null,
          continuationRunId: null,
          checkRequested: false,
          inputId: item.id,
        })
        void refresh(wait.wait_id)
      }
    },
  }
  return store
}
