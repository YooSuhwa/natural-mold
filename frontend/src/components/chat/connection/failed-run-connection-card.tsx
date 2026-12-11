'use client'

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import {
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
import { useOptionalServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-context'

import { ConnectionRequiredCard } from './connection-required-card'
import type { ConnectionStatus } from './use-connection-copy'
import { useChatConnectionAgentId } from './use-chat-connection-agent-id'

/** Failed-run cards closed with "작업 취소", by failed bubble id; kept across remounts. */
const dismissedFailedCards = new Set<string>()

/**
 * Whether the queue has been read since mount, so a missing retry target means "this input
 * cannot be retried" (steer, goal follow-up, agent input, resume run) and not "not loaded yet".
 */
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

/**
 * The connection card in a failed-run bubble (spec 1-5). Once the connection is confirmed it
 * retries the failed chat input once; an input that cannot be retried gets the noContinue
 * copy and never runs by itself. "작업 취소" leaves the plain failed bubble (`fallback`).
 */
export function FailedRunConnectionCard({
  messageId,
  requirements,
  fallback,
  children,
}: {
  readonly messageId: string
  readonly requirements: readonly ConnectionRequirement[]
  readonly fallback: ReactNode
  /** Shown under the card (the run summary), not with the fallback. */
  readonly children?: ReactNode
}) {
  const agentId = useChatConnectionAgentId()
  const resolution = useFailedMessageRetryAction(messageId)
  const retryAction = resolution.kind === 'available' ? resolution.retryAction : undefined
  const queueRead = useQueueRead(!retryAction)
  const reportError = useFailedRetryErrorToast()
  const [dismissed, setDismissed] = useState(() => dismissedFailedCards.has(messageId))
  // Status shown while the retry is in flight; it also keeps the surface once the queue has
  // taken the retry and the action is gone.
  const [retrying, setRetrying] = useState<ConnectionStatus | null>(null)
  const [attempt, setAttempt] = useState(0)
  // The server refused the card's own retry at start stage: this card shows that refusal.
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
      // The start-stage card stays closed for this retry's refusal: one card per refusal.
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
            // "다시 시도" of a transient item is not a check, so it gets no check-failed line.
            status: reason === 'retry' ? null : refusalStatusOf(again),
          })
        } else {
          // Another failure says nothing about the connection: drop the check-failed line.
          setRefused((shown) => (shown ? { ...shown, status: null } : shown))
        }
        // A fresh card: running again needs a new connection or check.
        setAttempt((count) => count + 1)
        reportError(error)
      } finally {
        release()
      }
    },
    [reportError, retryAction],
  )

  if (dismissed) return fallback
  const surface = retryAction || retrying ? 'failed' : queueRead ? 'noContinue' : null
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
        onCancel={() => {
          dismissedFailedCards.add(messageId)
          setDismissed(true)
        }}
      />
      {children}
    </div>
  )
}
