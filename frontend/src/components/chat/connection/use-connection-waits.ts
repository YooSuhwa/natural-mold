'use client'

import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useSyncExternalStore,
} from 'react'
import type { AssistantRuntime } from '@assistant-ui/react'
import { useQueryClient } from '@tanstack/react-query'

import {
  connectionWaitEnding,
  isActiveConnectionWait,
  onConnectionWait,
  type ConnectionWaitTarget,
  type SnapshotConnectionWait,
} from '@/lib/chat/connection-wait'
import {
  createConnectionWaitStore,
  type ConnectionWaitStore,
  type TrackedConnectionWait,
} from '@/lib/chat/connection-wait-store'
import type { ServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-contract'
import { readinessQueryKeys } from '@/lib/query-keys/readiness'

type Runtime = Pick<AssistantRuntime, 'thread'>

export interface ConnectionWaitScope {
  readonly store: ConnectionWaitStore
  readonly interruptRunId: string | null
}

export const ConnectionWaitContext = createContext<ConnectionWaitScope | null>(null)

const NO_WAITS: readonly TrackedConnectionWait[] = []
const noWaits = () => NO_WAITS
const ignore = () => () => {}

export function useConnectionWaits({
  conversationId,
  snapshotWaits,
  runtime,
  messageQueue,
  onClaimedRun,
  onRunCanceled,
  running,
}: {
  readonly conversationId: string
  readonly snapshotWaits: readonly SnapshotConnectionWait[] | undefined
  readonly runtime: Runtime
  readonly messageQueue: Pick<ServerMessageQueueController, 'refresh'>
  readonly onClaimedRun: (runId: string) => void
  readonly onRunCanceled: () => void
  readonly running: boolean
}) {
  const queryClient = useQueryClient()
  const latest = useRef({ runtime, messageQueue, onClaimedRun, onRunCanceled, queryClient })
  useLayoutEffect(() => {
    latest.current = { runtime, messageQueue, onClaimedRun, onRunCanceled, queryClient }
  }, [runtime, messageQueue, onClaimedRun, onRunCanceled, queryClient])
  const store = useMemo(
    () =>
      createConnectionWaitStore(conversationId, () => ({
        onEnded: (wait) => {
          if (wait.status === 'released' || wait.status === 'superseded') {
            void latest.current.queryClient.invalidateQueries({ queryKey: readinessQueryKeys.all })
          }
          if (wait.targetKind !== 'checkpoint') {
            void latest.current.messageQueue.refresh()
          } else if (wait.status === 'canceled') {
            latest.current.onRunCanceled()
          } else if (
            wait.status === 'released' &&
            wait.continuationRunId &&
            wait.continuation !== 'awaiting_other_slots'
          ) {
            latest.current.onClaimedRun(wait.continuationRunId)
          }
        },
        onGone: (wait) => {
          if (wait.targetKind !== 'checkpoint') void latest.current.messageQueue.refresh()
        },
        restoreText: (text) => {
          const composer = latest.current.runtime.thread.composer
          const draft = composer.getState()
          if (draft.text.trim() || draft.attachments.length > 0) {
            return { kind: 'textNotRestored', text }
          }
          composer.setText(text)
          return { kind: 'restored' }
        },
      })),
    [conversationId],
  )
  const waits = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot)
  useEffect(() => {
    if (snapshotWaits) store.sync(snapshotWaits)
  }, [snapshotWaits, store])
  useEffect(
    () =>
      onConnectionWait((signal) => {
        if (signal.conversationId !== conversationId) return
        store.dismissEnded()
        store.announce(signal)
        void latest.current.messageQueue.refresh()
      }),
    [conversationId, store],
  )
  useEffect(() => {
    if (running) store.clearNotices()
  }, [running, store])
  return { store, waits }
}

export function composerConnectionWaits(
  waits: readonly TrackedConnectionWait[],
  failedRunId: string | null,
): readonly TrackedConnectionWait[] {
  return waits.filter((wait) => {
    if (wait.dismissed) return false
    const owned =
      wait.targetKind === 'input' ||
      (wait.targetKind === 'retry' && wait.sourceRunId !== failedRunId)
    if (isActiveConnectionWait(wait)) return owned
    if (wait.status === 'released') return owned && !!wait.alreadyContinuing
    return connectionWaitEnding(wait) !== null
  })
}

function useStoreWaits(store: ConnectionWaitStore | undefined) {
  return useSyncExternalStore(
    store?.subscribe ?? ignore,
    store?.getSnapshot ?? noWaits,
    store?.getSnapshot ?? noWaits,
  )
}

export function useTrackedConnectionWaits(): readonly TrackedConnectionWait[] {
  return useStoreWaits(useContext(ConnectionWaitContext)?.store)
}

function useScopedWait(
  scope: ConnectionWaitScope | null,
  targetKind: ConnectionWaitTarget,
  sourceRunId: string | null | undefined,
) {
  const store = scope?.store
  const waits = useStoreWaits(store)
  if (!store || !sourceRunId) return null
  const matches = waits.filter(
    (wait) => wait.targetKind === targetKind && wait.sourceRunId === sourceRunId,
  )
  const wait = matches.find(isActiveConnectionWait) ?? matches.at(-1)
  return wait ? { store, wait } : null
}

export function useRetryConnectionWait(sourceRunId: string | null | undefined) {
  return useScopedWait(useContext(ConnectionWaitContext), 'retry', sourceRunId)
}

export function useCheckpointConnectionWait() {
  const scope = useContext(ConnectionWaitContext)
  return useScopedWait(scope, 'checkpoint', scope?.interruptRunId)
}
