'use client'

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import {
  failedRunIdFromTerminalMessageId,
  useFailedMessageRetryAction,
  useFailedRetryErrorToast,
} from '@/components/chat/failed-message-retry'
import {
  connectionRequirementsOf,
  refusalStatusOf,
  type ConnectionCheckFailedStatus,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'
import { claimConnectionRetry } from '@/lib/chat/connection-required-signal'
import { isActiveConnectionWait, returnsConnectionWaitText } from '@/lib/chat/connection-wait'
import { useOptionalServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-context'

import { ConnectionRequiredCard } from './connection-required-card'
import { ConnectionWaitCard } from './connection-wait-card'
import type { ConnectionStatus } from './use-connection-copy'
import { useChatConnectionAgentId } from './use-chat-connection-agent-id'
import { useRetryConnectionWait } from './use-connection-waits'

const dismissedFailedCards = new Set<string>()

function useQueueRead(needed: boolean): boolean {
  const controller = useOptionalServerMessageQueueController()
  const [read, setRead] = useState(false)
  useEffect(() => {
    if (!needed || !controller || read) return
    let live = true
    void controller
      .refresh()
      .catch(() => undefined)
      .finally(() => {
        if (live) setRead(true)
      })
    return () => {
      live = false
    }
  }, [controller, needed, read])
  return read || !controller
}

export function FailedRunConnectionCard({
  messageId,
  requirements,
  fallback,
  children,
}: {
  readonly messageId: string
  readonly requirements: readonly ConnectionRequirement[]
  readonly fallback: ReactNode
  readonly children?: ReactNode
}) {
  const agentId = useChatConnectionAgentId()
  const waiting = useRetryConnectionWait(failedRunIdFromTerminalMessageId(messageId))
  const resolution = useFailedMessageRetryAction(messageId)
  const retryAction = resolution.kind === 'available' ? resolution.retryAction : undefined
  const queueRead = useQueueRead(!retryAction)
  const reportError = useFailedRetryErrorToast()
  const [dismissed, setDismissed] = useState(() => dismissedFailedCards.has(messageId))
  const [retrying, setRetrying] = useState<ConnectionStatus | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [refused, setRefused] = useState<{
    readonly requirements: readonly ConnectionRequirement[]
    readonly status: ConnectionCheckFailedStatus | null
  } | null>(null)
  const running = useRef(false)

  const retry = useCallback(
    async (reason: 'auto' | 'recheck' | 'retry') => {
      if (!retryAction || running.current) return
      running.current = true
      setRetrying(reason === 'auto' ? 'connected' : 'retrying')
      const release = claimConnectionRetry(retryAction.failedInputId)
      try {
        await retryAction.execute(retryAction.failedInputId)
      } catch (error) {
        running.current = false
        setRetrying(null)
        const again = connectionRequirementsOf(error)
        if (again.length > 0) {
          setRefused({
            requirements: again,
            status: reason === 'retry' ? null : refusalStatusOf(again),
          })
        } else {
          setRefused((shown) => (shown ? { ...shown, status: null } : shown))
        }
        setAttempt((count) => count + 1)
        reportError(error)
      } finally {
        release()
      }
    },
    [reportError, retryAction],
  )

  if (dismissed || waiting?.wait.status === 'canceled') return fallback
  const dismiss = () => {
    dismissedFailedCards.add(messageId)
    setDismissed(true)
  }
  if (waiting && (isActiveConnectionWait(waiting.wait) || waiting.wait.status === 'released')) {
    return (
      <div className="space-y-2">
        <ConnectionWaitCard
          store={waiting.store}
          wait={waiting.wait.requirements.length ? waiting.wait : { ...waiting.wait, requirements }}
          agentId={agentId}
          surface="failed"
          onCanceled={dismiss}
          onCancelFallback={dismiss}
        />
        {children}
      </div>
    )
  }
  const returned = !!waiting && returnsConnectionWaitText(waiting.wait)
  const surface =
    retrying || (retryAction && !returned) ? 'failed' : queueRead || returned ? 'noContinue' : null
  if (!surface) return null
  const continues = surface === 'failed'
  return (
    <div className="space-y-2">
      <ConnectionRequiredCard
        key={`${surface}:${attempt}`}
        requirements={refused?.requirements ?? requirements}
        surface={surface}
        agentId={agentId}
        disabled={retrying !== null}
        canContinue={() => !running.current}
        status={retrying ?? undefined}
        initialStatus={refused?.status ?? null}
        initiallyAttempted={!!refused?.status}
        onAllDone={continues ? () => void retry('auto') : undefined}
        onRecheck={continues ? () => void retry('recheck') : undefined}
        onRetry={continues ? () => void retry('retry') : undefined}
        onCancel={dismiss}
      />
      {children}
    </div>
  )
}
