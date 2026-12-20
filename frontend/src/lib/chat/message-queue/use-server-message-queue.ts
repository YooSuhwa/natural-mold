'use client'

import { useEffect, useLayoutEffect, useMemo, useSyncExternalStore } from 'react'

import { useMainBinding } from '@/lib/ag-ui/main-conversation'
import { useAgentInboxAccepting } from '@/lib/hooks/use-feature-settings'
import { conversationRunInputsApi } from '@/lib/api/conversation-run-inputs'
import {
  awaitsOwnConnection,
  connectionHeldInputIds,
  isActiveConnectionWait,
  type QueueHoldingWait,
} from '@/lib/chat/connection-wait'
import { createServerMessageQueue } from './server-message-queue'
import type {
  ServerMessageQueueController,
  ServerMessageQueueOptions,
  ServerMessageQueueSnapshot,
} from './server-message-queue-contract'

const CLAIM_POLL_INTERVAL_MS = 1_000
const INBOX_POLL_INTERVAL_MS = 10_000
const NO_WAITS: readonly QueueHoldingWait[] = []

type UseServerMessageQueueOptions = Pick<
  ServerMessageQueueOptions,
  'conversationId' | 'submit' | 'onClaimedRun' | 'resolveRequestInputId'
> & {
  readonly createRequestId?: () => string
  readonly pollIntervalMs?: number
  readonly enabled?: boolean
  readonly outputPolicyVersion?: string
  readonly connectionWaits?: readonly QueueHoldingWait[]
}

function randomRequestId(): string {
  return crypto.randomUUID()
}

const uninitializedSubmit: ServerMessageQueueOptions['submit'] = async () => {
  throw new Error('Server message queue callbacks are not initialized')
}
const ignoreClaimedRun: ServerMessageQueueOptions['onClaimedRun'] = () => undefined

export function useServerMessageQueue({
  conversationId,
  submit,
  onClaimedRun,
  resolveRequestInputId,
  createRequestId = randomRequestId,
  pollIntervalMs = CLAIM_POLL_INTERVAL_MS,
  enabled = true,
  outputPolicyVersion,
  connectionWaits = NO_WAITS,
}: UseServerMessageQueueOptions) {
  const binding = useMainBinding(conversationId)
  const controller = useMemo(
    () =>
      createServerMessageQueue({
        conversationId,
        api: conversationRunInputsApi,
        binding,
        submit: uninitializedSubmit,
        onClaimedRun: ignoreClaimedRun,
        createRequestId: randomRequestId,
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [conversationId, outputPolicyVersion, binding],
  )
  useLayoutEffect(() => {
    controller.updateCallbacks({ submit, onClaimedRun, createRequestId, resolveRequestInputId })
    return () => {
      controller.updateCallbacks({
        submit: uninitializedSubmit,
        onClaimedRun: ignoreClaimedRun,
        createRequestId,
      })
    }
  }, [controller, createRequestId, onClaimedRun, submit, resolveRequestInputId])
  const snapshot = useSyncExternalStore(
    controller.subscribe,
    controller.getSnapshot,
    controller.getSnapshot,
  )

  useEffect(() => {
    if (enabled) void controller.refresh()
  }, [controller, enabled])

  const awaitingClaim = isAwaitingClaim(snapshot, connectionWaits)
  useEffect(() => {
    if (!enabled || !awaitingClaim) return
    const timer = window.setInterval(() => void controller.refresh(), pollIntervalMs)
    return () => window.clearInterval(timer)
  }, [awaitingClaim, controller, enabled, pollIntervalMs])

  return { controller, snapshot }
}

function isAwaitingClaim(
  snapshot: ServerMessageQueueSnapshot,
  connectionWaits: readonly QueueHoldingWait[],
): boolean {
  const held = connectionHeldInputIds(snapshot.items, connectionWaits)
  const { lastOperation } = snapshot
  return (
    (lastOperation.kind === 'queued' && !held.has(lastOperation.inputId)) ||
    lastOperation.kind === 'reconciling' ||
    snapshot.items.some((item) => item.status === 'pending' && !held.has(item.id))
  )
}

function holdsArrivals(
  snapshot: ServerMessageQueueSnapshot,
  connectionWaits: readonly QueueHoldingWait[],
): boolean {
  return (
    connectionWaits.some(
      (wait) => wait.targetKind === 'retry' && !!wait.inputId && isActiveConnectionWait(wait),
    ) || snapshot.items.some((item) => awaitsOwnConnection(item, connectionWaits))
  )
}

export function useWatchForQueueArrivals(
  conversationId: string | null | undefined,
  controller: ServerMessageQueueController,
  snapshot: ServerMessageQueueSnapshot,
  connectionWaits: readonly QueueHoldingWait[] = NO_WAITS,
) {
  const enabled = useAgentInboxAccepting()
  const watch =
    Boolean(conversationId) &&
    enabled &&
    !isAwaitingClaim(snapshot, connectionWaits) &&
    !holdsArrivals(snapshot, connectionWaits)
  useEffect(() => {
    if (!watch) return
    const refreshVisible = () => {
      if (document.visibilityState === 'visible') void controller.refresh()
    }
    const timer = window.setInterval(refreshVisible, INBOX_POLL_INTERVAL_MS)
    document.addEventListener('visibilitychange', refreshVisible)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refreshVisible)
    }
  }, [watch, controller])
}
