'use client'

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ConversationGateNotice } from '@/lib/chat-runs/conversation-gate-error'
import type { Message, MessagesEnvelope } from '@/lib/types'
import { createAgUiChatSession } from './chat-history'
import { MoldyAgUiAgent, type LocalSendFailure } from './moldy-agent'

import type { BudgetRecovery } from '@/lib/types/usage'

import type { MainContext } from './moldy-agent-input'

import { useMainBinding } from './main-conversation'

interface ChatSessionOptions {
  readonly main?: MainContext
  readonly accessRevision?: string
  readonly onAccessConflict?: (errorCode: string, text?: string) => void
  readonly onMainConflict?: (text: string) => void
  readonly onMainBlocked?: (text: string, reason?: 'quota') => void
  readonly onBranchConflict?: () => void
  readonly onSendFailure?: (failure: LocalSendFailure) => void
  readonly onQuotaDenied?: (stop: BudgetRecovery) => void
  readonly gateNotice?: (notice: ConversationGateNotice) => string
  readonly workflowDraftRevision?: number
  readonly conversationId: string
  readonly serverMessages: readonly Message[]
  readonly onBeforeNewMessage?: () => void
  readonly onNewMessageAccepted?: () => void
  readonly onHistoryDisplay?: (
    conversationId: string,
    display: MessagesEnvelope | null | undefined,
  ) => void
}

function createChatConnection(initial: ChatSessionOptions) {
  let current = initial
  const { conversationId } = initial
  const agent = new MoldyAgUiAgent({
    main: initial.main,
    accessRevision: () => current.accessRevision,
    onAccessConflict: (code, text) => current.onAccessConflict?.(code, text),
    onMainConflict: initial.onMainConflict,
    onMainBlocked: (text, reason) => current.onMainBlocked?.(text, reason),
    onBranchConflict: () => current.onBranchConflict?.(),
    conversationId,
    gateNotice: (notice) => current.gateNotice?.(notice) ?? notice,
    workflowDraftRevision: () => current.workflowDraftRevision,
    onSendFailure: (failure) => current.onSendFailure?.(failure),
    onQuotaDenied: (stop) => current.onQuotaDenied?.(stop),
    onBeforeSubmit: () => {
      session.invalidateHistoryRead()
      current.onBeforeNewMessage?.()
    },
    onAccepted: ({ publicRunId, physicalRunId, branched }) => {
      session.onRunAccepted({ runId: publicRunId, physicalRunId, branched })
      current.onNewMessageAccepted?.()
    },
    onConnectionWaitAccepted: () => current.onNewMessageAccepted?.(),
    onRunClaimed: ({ publicRunId, physicalRunId }) => {
      session.onRunClaimed({ runId: publicRunId, physicalRunId })
    },
    onPublicEvent: (event, source) => session.onPublicEvent(event, source),
  })
  const session = createAgUiChatSession({
    conversationId,
    readSnapshot: (signal, isCurrent) =>
      agent.readSnapshot({
        signal,
        isCurrent,
        includeDisplay: current.onHistoryDisplay !== undefined,
      }),
    readTurnDelta: (runId, afterCheckpointId, signal) =>
      agent.readTurnDelta(runId, afterCheckpointId, signal),
    readHistoryPage: initial.onHistoryDisplay
      ? (before, signal, isCurrent) => agent.readHistoryPage(before, signal, isCurrent)
      : undefined,
    onSnapshot: (snapshot) =>
      current.onHistoryDisplay?.(conversationId, snapshot ? (snapshot.display ?? null) : undefined),
    getServerMessages: () => current.serverMessages,
  })
  return {
    agent,
    session,
    update(next: ChatSessionOptions) {
      current = next
    },
  }
}

export function useChatSession(options: ChatSessionOptions) {
  const binding = useMainBinding(options.conversationId)
  const current = useMemo(
    () => ({
      ...options,
      main: binding?.main,
      onMainConflict: binding?.onMainConflict,
      accessRevision: binding?.accessRevision,
      onAccessConflict: binding?.onAccessConflict,
    }),
    [options, binding],
  )
  const [connection] = useState(() => createChatConnection(current))
  useLayoutEffect(() => {
    connection.update(current)
  }, [connection, current])

  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      queueMicrotask(() => {
        if (mounted.current) return
        connection.agent.dispose()
        connection.session.dispose()
      })
    }
  }, [connection])

  return connection
}

export async function submitDraftMessage(
  conversationId: string,
  main: MainContext | undefined,
  input: {
    accessRevision?: string
    composerRefs?: import('./composer-refs').ComposerRefs
    resourceContext?: {
      readonly resources: readonly import('@/lib/chat/context/resource-context').ResourceContextReference[]
    }
    id: string
    text: string
    attachmentIds: readonly string[]
  },
) {
  const agent = new MoldyAgUiAgent({
    conversationId,
    main,
    accessRevision: () => input.accessRevision,
  })
  try {
    return await agent.submitQueuedInput(input, 'enqueue', input.id)
  } finally {
    agent.dispose()
  }
}
