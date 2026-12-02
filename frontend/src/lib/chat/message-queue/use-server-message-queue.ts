'use client'

import { useEffect, useLayoutEffect, useMemo, useSyncExternalStore } from 'react'

import { useAgentInboxAccepting } from '@/lib/hooks/use-feature-settings'
import { conversationRunInputsApi } from '@/lib/api/conversation-run-inputs'
import { createServerMessageQueue } from './server-message-queue'
import type {
  ServerMessageQueueController,
  ServerMessageQueueOptions,
  ServerMessageQueueSnapshot,
} from './server-message-queue-contract'

const CLAIM_POLL_INTERVAL_MS = 1_000
const INBOX_POLL_INTERVAL_MS = 10_000

type UseServerMessageQueueOptions = Pick<
  ServerMessageQueueOptions,
  'conversationId' | 'submit' | 'onClaimedRun' | 'resolveRequestInputId'
> & {
  readonly createRequestId?: () => string
  readonly pollIntervalMs?: number
  readonly enabled?: boolean
  readonly outputPolicyVersion?: string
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
}: UseServerMessageQueueOptions) {
  const controller = useMemo(
    () =>
      createServerMessageQueue({
        conversationId,
        api: conversationRunInputsApi,
        submit: uninitializedSubmit,
        onClaimedRun: ignoreClaimedRun,
        createRequestId: randomRequestId,
      }),
    // A policy change retires cached rows and pending reads together.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [conversationId, outputPolicyVersion],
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

  const awaitingClaim = isAwaitingClaim(snapshot)
  useEffect(() => {
    if (!enabled || !awaitingClaim) return
    const timer = window.setInterval(() => void controller.refresh(), pollIntervalMs)
    return () => window.clearInterval(timer)
  }, [awaitingClaim, controller, enabled, pollIntervalMs])

  return { controller, snapshot }
}

function isAwaitingClaim(snapshot: ServerMessageQueueSnapshot): boolean {
  return (
    snapshot.lastOperation.kind === 'queued' ||
    snapshot.lastOperation.kind === 'reconciling' ||
    snapshot.items.some((item) => item.status === 'pending')
  )
}

/** Keep an open conversation current even when a separate process supplied its first input. */
export function useWatchForQueueArrivals(
  conversationId: string | null | undefined,
  controller: ServerMessageQueueController,
  snapshot: ServerMessageQueueSnapshot,
) {
  const enabled = useAgentInboxAccepting()
  const watch = Boolean(conversationId) && enabled && !isAwaitingClaim(snapshot)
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
