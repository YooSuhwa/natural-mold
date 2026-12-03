import { useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '@/lib/api/client'
import type {
  RoomCommand,
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineMessage,
} from '@/lib/ag-ui/room-types'
import { RoomDeleteWorkPrompt } from './room-delete-work-dialog'

interface Options {
  refreshing?: boolean
  enabled: boolean
  assignments: readonly RoomTimelineAssignment[]
  messages: readonly RoomTimelineMessage[]
  participants: readonly RoomRosterEntry[]
  submit: (command: RoomCommand, key: string) => Promise<void>
}

interface DeleteIntent {
  messageId: string
  version: number
  key: string
  targetIds: readonly string[]
}

interface Notice extends DeleteIntent {
  confirmed: boolean
}

function active(assignment: RoomTimelineAssignment) {
  return assignment.canCancel && ['running', 'queued', 'waiting'].includes(assignment.status)
}

function mine(message: RoomTimelineMessage, version: number) {
  return (
    message.version === version &&
    message.author.kind === 'user' &&
    message.author.isSelf &&
    message.canDelete &&
    (message.state === 'posted' || message.state === 'edited')
  )
}

function currentTargets(view: Options | null, intent: DeleteIntent) {
  if (!view?.enabled) return []
  const source = view.messages.find((message) => message.id === intent.messageId)
  if (
    !source ||
    !(
      mine(source, intent.version) ||
      (source.state === 'deleted' && source.version === intent.version + 1)
    )
  )
    return []
  return view.assignments.filter(
    (assignment) =>
      assignment.messageId === intent.messageId &&
      intent.targetIds.includes(assignment.id) &&
      active(assignment),
  )
}

function uncertain(error: unknown) {
  if (error instanceof DOMException && error.name === 'AbortError') return false
  return !(error instanceof ApiError) || error.status >= 500
}

/** Lives in the scoped room shell: deletion can replace the source row before its receipt arrives. */
export function useRoomDeleteWork(view: Options) {
  const [notices, setNotices] = useState<Notice[]>([])
  const live = useRef<Options | null>(null)
  const refreshWaiters = useRef(new Set<() => void>())
  useLayoutEffect(() => {
    const waiters = refreshWaiters.current
    return () => {
      live.current = null
      for (const resolve of waiters) resolve()
      waiters.clear()
    }
  }, [])
  useLayoutEffect(() => {
    live.current = view
    if (!view.refreshing) {
      for (const resolve of refreshWaiters.current) resolve()
      refreshWaiters.current.clear()
    }
  }, [view])

  const candidates = notices.map((notice) => currentTargets(view, notice))
  // Forget withdrawn grants and completed attempts, even if this shell stays mounted.
  if (
    !view.refreshing &&
    candidates.some((targets, index) => targets.length !== notices[index].targetIds.length)
  ) {
    setNotices(
      notices.flatMap((notice, index) =>
        candidates[index].length
          ? [{ ...notice, targetIds: candidates[index].map((a) => a.id) }]
          : [],
      ),
    )
  }

  function dismiss(key: string) {
    setNotices((previous) => previous.filter((notice) => notice.key !== key))
  }

  function remember(intent: DeleteIntent, confirmed: boolean) {
    const targets = currentTargets(live.current, intent)
    if (!targets.length) {
      dismiss(intent.key)
      return
    }
    const notice = { ...intent, confirmed, targetIds: targets.map((a) => a.id) }
    setNotices((previous) => [...previous.filter((n) => n.key !== intent.key), notice])
  }

  async function confirmDelete(intent: DeleteIntent) {
    const command = {
      operation: 'room_delete',
      messageId: intent.messageId,
      expectedVersion: intent.version,
    } as const
    try {
      await view.submit(command, intent.key)
    } catch (error) {
      if (live.current?.refreshing) {
        await new Promise<void>((resolve) => refreshWaiters.current.add(resolve))
      }
      const latest = live.current
      if (!latest || !currentTargets(latest, intent).length) throw error
      const deleted = latest.messages.some(
        (m) =>
          m.id === intent.messageId && m.state === 'deleted' && m.version === intent.version + 1,
      )
      const reset = error instanceof DOMException && error.name === 'AbortError'
      if (!uncertain(error) && !(reset && deleted)) throw error
      // A lost response may coincide with the tombstone unmounting the retry button.
      // Recover the original receipt using the identical payload and command UUID.
      try {
        await latest.submit(command, intent.key)
      } catch (retryError) {
        if (uncertain(retryError)) remember(intent, false)
        else dismiss(intent.key)
        throw retryError
      }
    }
    remember(intent, true)
  }

  async function removeMessage(message: RoomTimelineMessage, key: string) {
    const latest = live.current
    const source = latest?.messages.find((m) => m.id === message.id)
    if (!latest?.enabled || !source || !mine(source, message.version))
      throw new DOMException('Room deletion is no longer permitted', 'AbortError')
    const targetIds = latest.assignments
      .filter((a) => a.messageId === source.id && active(a))
      .map((a) => a.id)
    await confirmDelete({ messageId: source.id, version: source.version, key, targetIds })
  }

  const index = candidates.findIndex(
    (targets, index) =>
      targets.length > 0 &&
      (notices[index].confirmed ||
        view.messages.some((m) => m.id === notices[index].messageId && m.state === 'deleted')),
  )
  const current = notices[index]
  const prompt = current ? (
    <RoomDeleteWorkPrompt
      key={current.key}
      confirmed={current.confirmed}
      assignments={candidates[index]}
      participants={view.participants}
      dismiss={() => dismiss(current.key)}
      verify={() => confirmDelete(current)}
      stop={async (assignmentId, key) => {
        const latest = live.current
        if (
          !latest ||
          !current.confirmed ||
          !currentTargets(latest, current).some((a) => a.id === assignmentId)
        )
          throw new DOMException('Room assignment is no longer stoppable', 'AbortError')
        await latest.submit({ operation: 'room_cancel', assignmentId }, key)
        setNotices((previous) =>
          previous.flatMap((notice) => {
            if (notice.key !== current.key) return [notice]
            const remaining = notice.targetIds.filter((id) => id !== assignmentId)
            return remaining.length ? [{ ...notice, targetIds: remaining }] : []
          }),
        )
      }}
    />
  ) : null
  return { removeMessage, prompt }
}
