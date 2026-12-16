'use client'

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { KeyRoundIcon, XIcon } from 'lucide-react'

import { useApprovalNavigation } from '@/components/chat/approval-navigation'
import { IconButton } from '@/components/shared/icon-button'
import { ApiError } from '@/lib/api/client'
import type { ConnectionSurface } from '@/lib/chat/connection-requirement'
import {
  connectionWaitEnding,
  connectionWaitStatus,
  isActiveConnectionWait,
  returnsConnectionWaitText,
} from '@/lib/chat/connection-wait'
import type { ConnectionWaitStore, TrackedConnectionWait } from '@/lib/chat/connection-wait-store'
import { reportClientWarning } from '@/lib/logging/client-logger'
import { cn } from '@/lib/utils'

import { ConnectionRequiredCard, RestoredNote } from './connection-required-card'
import { useConnectionCopy, type ConnectionStatus } from './use-connection-copy'

const WAIT_POLL_INTERVAL_MS = 3_000
const CHECKPOINT_CANCEL_UNAVAILABLE = 'TOOL_CONNECTION_WAIT_CHECKPOINT_CANCEL_UNAVAILABLE'

export function useConnectionWaitPolling(
  store: ConnectionWaitStore,
  waitId: string,
  active: boolean,
) {
  useEffect(() => {
    if (!active) return
    const read = () => {
      if (document.visibilityState !== 'hidden') void store.refresh(waitId)
    }
    const timer = window.setInterval(read, WAIT_POLL_INTERVAL_MS)
    document.addEventListener('visibilitychange', read)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', read)
    }
  }, [active, store, waitId])
}

function stillWaiting(store: ConnectionWaitStore, waitId: string): boolean {
  const latest = store.getSnapshot().find((tracked) => tracked.waitId === waitId)
  return latest !== undefined && isActiveConnectionWait(latest)
}

function waitStatus(wait: TrackedConnectionWait): ConnectionStatus | null {
  if (wait.alreadyContinuing) return 'alreadyContinuing'
  return connectionWaitStatus(wait)
}

export function useConnectionWaitActions(
  store: ConnectionWaitStore,
  wait: TrackedConnectionWait,
  {
    onCanceled,
    onCancelFallback,
  }: { readonly onCanceled?: () => void; readonly onCancelFallback?: () => void } = {},
) {
  const copy = useConnectionCopy()
  const navigation = useApprovalNavigation()
  const [statusEvent, setStatusEvent] = useState(() => ({
    id: 0,
    status: waitStatus(wait),
  }))
  const [revision, setRevision] = useState(wait.revision)
  const [refusal, setRefusal] = useState(wait.revision)
  if (wait.revision !== revision) {
    setRevision(wait.revision)
    setStatusEvent((shown) => ({ id: shown.id + 1, status: waitStatus(wait) }))
    if (wait.status === 'waiting' && wait.lastOutcome === 'unresolved') setRefusal(wait.revision)
  }
  const [canceling, setCanceling] = useState(false)
  const pendingCancel = useRef<Promise<void> | null>(null)
  const active = isActiveConnectionWait(wait)
  useConnectionWaitPolling(store, wait.waitId, active)

  const show = (status: ConnectionStatus) =>
    setStatusEvent((shown) => ({ id: shown.id + 1, status }))
  const check = () => {
    store.check(wait.waitId).catch((error: unknown) => {
      reportClientWarning('ConnectionWaitCard', 'Could not request a connection check', error)
      show('checkUnavailable')
    })
  }
  const cancel = (): Promise<void> => {
    if (pendingCancel.current) return pendingCancel.current
    setCanceling(true)
    show('canceling')
    const request = store
      .cancel(wait.waitId)
      .then(
        (ended) => {
          if (ended?.status === 'canceled') {
            navigation?.announce(copy.endedTitle('canceled'))
            onCanceled?.()
          } else if (!ended?.alreadyContinuing) onCancelFallback?.()
        },
        (error: unknown) => {
          if (error instanceof ApiError && error.code === CHECKPOINT_CANCEL_UNAVAILABLE) {
            onCancelFallback?.()
            return
          }
          reportClientWarning('ConnectionWaitCard', 'Could not cancel the connection wait', error)
          show('cancelFailed')
        },
      )
      .finally(() => {
        pendingCancel.current = null
        setCanceling(false)
      })
    pendingCancel.current = request
    return request
  }
  return { active, canceling, statusEvent, refusal, check, cancel }
}

export function ConnectionWaitCard({
  store,
  wait,
  agentId,
  surface,
  onCanceled,
  onCancelFallback,
  className,
}: {
  readonly store: ConnectionWaitStore
  readonly wait: TrackedConnectionWait
  readonly agentId: string | null | undefined
  readonly surface: Extract<ConnectionSurface, 'start' | 'failed'>
  readonly onCanceled?: () => void
  readonly onCancelFallback?: () => void
  readonly className?: string
}) {
  const { active, canceling, statusEvent, refusal, check, cancel } = useConnectionWaitActions(
    store,
    wait,
    { onCanceled, onCancelFallback },
  )
  return (
    <ConnectionRequiredCard
      requirements={wait.requirements}
      surface={surface}
      agentId={agentId}
      disabled={!active || canceling}
      canContinue={() => stillWaiting(store, wait.waitId)}
      initialStatus={statusEvent.status}
      statusEvent={statusEvent}
      refusal={refusal}
      onCheck={check}
      onRetry={check}
      onCancel={cancel}
      className={className}
    />
  )
}

export function EndedConnectionWaitCard({
  store,
  wait,
  failedRunId,
  onClose,
  className,
}: {
  readonly store: ConnectionWaitStore
  readonly wait: TrackedConnectionWait
  readonly failedRunId: string | null
  readonly onClose: () => void
  readonly className?: string
}) {
  const copy = useConnectionCopy()
  useConnectionWaitPolling(
    store,
    wait.waitId,
    !wait.dismissed && wait.restore === undefined && returnsConnectionWaitText(wait),
  )
  const ending = connectionWaitEnding(wait, failedRunId)
  if (!ending) return null
  const { restore } = wait
  const missed =
    restore?.kind === 'textNotRestored' ? (
      <RestoredNote
        restored={{ kind: 'textNotRestored', text: restore.text, hadAttachments: false }}
      />
    ) : null
  let body: ReactNode = null
  if (ending === 'canceled') {
    body = (
      <>
        <p className="text-muted-foreground break-keep">
          {copy.endedBody('canceled')}
          {restore?.kind === 'restored' && <> {copy.textRestored()}</>}
        </p>
        {missed}
      </>
    )
  } else if (ending === 'expiredRun') {
    body = <p className="text-muted-foreground break-keep">{copy.endedBody('expiredRun')}</p>
  } else {
    body =
      restore?.kind === 'restored' ? (
        <p className="text-muted-foreground break-keep">
          {ending === 'superseded' ? copy.textRestored() : copy.endedBody(ending)}
        </p>
      ) : (
        missed
      )
  }
  const title = copy.endedTitle(ending)
  return (
    <section
      aria-label={title}
      className={cn(
        'moldy-chat-card moldy-status-warn w-full overflow-hidden border border-border bg-card text-foreground wrap-anywhere',
        className,
      )}
    >
      <div className="flex items-center gap-2 border-b border-border/60 px-4 py-3">
        <KeyRoundIcon className="moldy-status-icon size-4 shrink-0" />
        <h3 className="min-w-0 flex-1 text-sm font-medium break-keep">{title}</h3>
        <IconButton
          label={copy.closeNotice()}
          size="icon-sm"
          className="pointer-coarse:size-11"
          onClick={onClose}
        >
          <XIcon className="size-3.5" />
        </IconButton>
      </div>
      {body && <div className="space-y-3 p-4 text-sm">{body}</div>}
    </section>
  )
}

export function ConnectionWaitCards({
  store,
  waits,
  agentId,
  failedRunId,
}: {
  readonly store: ConnectionWaitStore
  readonly waits: readonly TrackedConnectionWait[]
  readonly agentId: string
  readonly failedRunId: string | null
}) {
  return waits.map((wait) =>
    connectionWaitEnding(wait) ? (
      <EndedConnectionWaitCard
        key={wait.waitId}
        store={store}
        wait={wait}
        failedRunId={failedRunId}
        onClose={() => store.dismiss(wait.waitId)}
        className="mb-2"
      />
    ) : (
      <ConnectionWaitCard
        key={wait.waitId}
        store={store}
        wait={wait}
        agentId={agentId}
        surface={wait.targetKind === 'input' ? 'start' : 'failed'}
        className="mb-2"
      />
    ),
  )
}
