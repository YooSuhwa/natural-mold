'use client'

import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import type { AttachmentAdapter, DictationAdapter, FeedbackAdapter } from '@assistant-ui/react'
import { useAgUiRuntime, type AgUiInterrupt } from '@assistant-ui/react-ag-ui'
import { useTranslations } from 'next-intl'
import { currentAgUiApprovalKey } from '@/lib/ag-ui/approval-admission'
import { AgUiActivityProvider } from '@/lib/ag-ui/activity-context'
import { MOLDY_AG_UI_DATA_UI } from '@/lib/ag-ui/activity-data-ui'
import { useMoldyAgUiActivityEffects } from '@/lib/ag-ui/activity-effects'
import { mergeAgUiRunActivities } from '@/lib/ag-ui/activity-native-summary'
import { toMoldyRunActivities } from '@/lib/ag-ui/activity-projection'
import { AgUiFollowupCompletionContext } from '@/lib/ag-ui/followup-completion-context'
import { AgUiInboxMessageContext, AgUiSteerMessageContext } from '@/lib/ag-ui/chat-message-identity'
import { AgUiChatActionContext } from '@/lib/ag-ui/chat-action-context'
import { agUiAttachmentAdapter, agUiFeedbackAdapter } from '@/lib/ag-ui/chat-adapters'
import { useAgUiChatActions } from '@/lib/ag-ui/chat-actions'
import { useAgUiHitlActions } from '@/lib/ag-ui/chat-actions-interrupts'
import { useChatSession } from '@/lib/ag-ui/use-chat-session'
import { useCanceledRunSummary } from '@/lib/ag-ui/use-canceled-run-summary'
import { useDurableAgUiHistory } from '@/lib/ag-ui/use-durable-ag-ui-history'
import { ALL_DATA_UI } from '@/lib/chat/data-ui'
import { blocksInputRetry } from '@/lib/chat-runs/recovery-error'
import { terminalRunNotice } from '@/lib/chat/run-terminal-notice'
import { AgUiSubagentRuntimeProvider } from '@/lib/chat/langgraph-runtime/subagent-runtime'
import type { ConversationRuntimeStatus } from '@/lib/stores/chat-navigator-store'
import type { ConversationRun, Message, MessagesEnvelope } from '@/lib/types'
import { AgUiChildPendingForms } from './ag-ui-child-pending-forms'
import { supportsConversationCommands } from './chat-presets'
import { RuntimeFrame, type ThreadRenderProps } from './chat-runtime-frame'
import { CanceledRunSummaryContext } from './run-summary'

const DATA_UI = [...ALL_DATA_UI, ...MOLDY_AG_UI_DATA_UI] as const

interface AgUiRuntimeSectionProps {
  readonly agentId: string
  readonly attachmentAdapter?: AttachmentAdapter
  readonly conversationId: string
  readonly dictationAdapter?: DictationAdapter
  readonly feedbackAdapter?: FeedbackAdapter
  readonly onBeforeNewMessage?: () => void
  readonly onNewMessageAccepted?: () => void
  readonly onHistoryDisplay?: (conversationId: string, display: MessagesEnvelope | null) => void
  readonly onRuntimeStatusChange: (status: ConversationRuntimeStatus) => void
  readonly onStreamEnd: (didMutate: boolean) => void
  readonly serverActiveRunId?: string | null
  readonly unsteerableRunId?: string | null
  readonly serverLatestRun: ConversationRun | null
  readonly serverMessages: readonly Message[]
  readonly threadProps: ThreadRenderProps
  readonly enableMessageQueue?: boolean
  readonly sendDisabled?: boolean
  readonly workflowDraftRevision?: number
}

export function AgUiRuntimeSection(props: AgUiRuntimeSectionProps) {
  const { conversationId, agentId, serverMessages, threadProps } = props
  const isDedicated = !supportsConversationCommands(threadProps.chatPreset)
  const t = useTranslations('chat.page')
  const tReconnect = useTranslations('chat.reconnect')
  const { agent, session } = useChatSession(props)
  const readSnapshot = useCallback(
    (signal?: AbortSignal) => agent.readSnapshot({ signal }),
    [agent],
  )
  const state = useSyncExternalStore(session.subscribe, session.getSnapshot, session.getSnapshot)
  const adapters = useMemo(
    () => ({
      history: session.history,
      attachments: props.attachmentAdapter && agUiAttachmentAdapter(props.attachmentAdapter),
      feedback: props.feedbackAdapter && agUiFeedbackAdapter(props.feedbackAdapter, readSnapshot),
      dictation: props.dictationAdapter,
    }),
    [session, readSnapshot, props.attachmentAdapter, props.feedbackAdapter, props.dictationAdapter],
  )
  const runtime = useAgUiRuntime({
    agent,
    adapters,
    resumeTranscript: 'appended',
    showThinking: false,
    autoCancelPendingToolCalls: false,
    unstable_enableMessageQueue: false,
    isSendDisabled:
      props.sendDisabled || threadProps.readOnlyConversation || state.readDenied || !state.snapshot,
  })

  const [claimedRunId, setClaimedRunId] = useState<string | null>(null)
  const { onStreamEnd, onRuntimeStatusChange } = props
  const onSettled = useCallback(() => onStreamEnd(false), [onStreamEnd])
  const isRunning = useDurableAgUiHistory({
    runtime,
    session,
    conversationId,
    agent,
    readOnly: threadProps.readOnlyConversation,
    onSettled,
    serverActiveRunId: state.snapshot?.display
      ? claimedRunId
      : (props.serverActiveRunId ?? claimedRunId),
  })
  const loadOlderHistory = useCallback(
    async (all = false) => {
      const olderCursor = session.getSnapshot().olderCursor
      if (!olderCursor || runtime.thread.getState().isRunning || agent.isRunning) return false
      try {
        const repo = await session.refreshRepository({ olderCursor: all ? undefined : olderCursor })
        if (runtime.thread.getState().isRunning || agent.isRunning) return false
        runtime.thread.import(repo)
        return true
      } catch {
        return false
      }
    },
    [agent, runtime, session],
  )
  useEffect(() => {
    onRuntimeStatusChange(isRunning ? 'running' : 'idle')
  }, [isRunning, onRuntimeStatusChange])

  const { actions, messageQueue, retryFailedInput } = useAgUiChatActions({
    agent,
    conversationId,
    attachmentAdapter: adapters.attachments,
    activeRunId: state.activeRunId,
    activePhysicalRunId: state.physicalRunId,
    runtimeIsRunning: isRunning,
    conversationCommandsEnabled: !isDedicated,
    queueEnabled:
      !isDedicated && !threadProps.readOnlyConversation && props.enableMessageQueue !== false,
    onClaimedRun: setClaimedRunId,
  })
  const getReadyBatchKey = useCallback(
    (pending: readonly AgUiInterrupt[]) =>
      threadProps.readOnlyConversation
        ? null
        : currentAgUiApprovalKey(conversationId, session.getSnapshot(), pending),
    [conversationId, session, threadProps.readOnlyConversation],
  )
  const hitl = useAgUiHitlActions({ runtime, conversationId, agentId, getReadyBatchKey })
  const activityRunId = state.physicalRunId ?? state.lastTerminalPhysicalRunId
  const activities = useMemo(
    () =>
      activityRunId
        ? mergeAgUiRunActivities(
            state.nativeActivities,
            toMoldyRunActivities(state.activities, activityRunId),
            activityRunId,
          )
        : [],
    [state.nativeActivities, state.activities, activityRunId],
  )
  useMoldyAgUiActivityEffects(conversationId, state.activities, {
    runId: activityRunId,
    liveActivityIds: state.liveActivityIds,
    serverMessages: state.snapshot && !state.readDenied ? serverMessages : undefined,
  })

  const canceledSummary = useCanceledRunSummary(conversationId, state, props.serverLatestRun)
  if (state.readDenied) {
    return (
      <p role="alert" className="p-4 text-sm text-muted-foreground">
        {t('historyUnavailable')}
      </p>
    )
  }

  const fallbackNotice = props.serverLatestRun && terminalRunNotice(props.serverLatestRun)
  const currentFailure = state.failedPhysicalRunId ?? undefined
  const matchingNotice = fallbackNotice?.id === currentFailure ? fallbackNotice : null
  const failureReason = state.recoveryError ?? matchingNotice?.recoveryError
  const selectedRun = state.snapshot?.selectedPhysicalRunId
  const isModelRefused =
    !!currentFailure &&
    currentFailure === activityRunId &&
    (!selectedRun || currentFailure === selectedRun) &&
    !state.activeRunId &&
    failureReason === 'model_refused'
  const isStale =
    !!currentFailure &&
    currentFailure === activityRunId &&
    !state.activeRunId &&
    state.nativeActivities.some(
      (entry) => entry.runId === currentFailure && entry.terminalRunStatus === 'stale',
    )
  return (
    <RuntimeFrame
      runtime={runtime}
      threadProps={{
        ...threadProps,
        enableAttachments: Boolean(adapters.attachments),
        loadOlderHistory: state.olderCursor ? loadOlderHistory : undefined,
        olderHistoryDisabled: isRunning,
        emptyContent: isStale || isModelRefused ? false : threadProps.emptyContent,
        threadHeader: (
          <>
            {threadProps.threadHeader}
            {isStale && (
              <p role="status" className="px-4 py-2 text-sm text-muted-foreground">
                {tReconnect('stale')}
              </p>
            )}
            {isModelRefused && (
              <p role="status" className="px-4 py-2 text-sm text-muted-foreground">
                {t('recovery.model_refused')}
              </p>
            )}
            {!isDedicated && !threadProps.readOnlyConversation && (
              <AgUiChildPendingForms
                conversationId={conversationId}
                snapshot={state}
                readSnapshot={readSnapshot}
              />
            )}
          </>
        ),
      }}
      steerTarget={{
        activeRunId: state.physicalRunId === props.unsteerableRunId ? null : state.physicalRunId,
        approvalRunId:
          !threadProps.readOnlyConversation &&
          !(
            props.serverLatestRun?.steer_enabled === false &&
            props.serverLatestRun.id === state.snapshot?.physicalInterruptRunId
          ) &&
          currentAgUiApprovalKey(conversationId, state, state.interrupts)
            ? state.snapshot?.physicalInterruptRunId
            : null,
      }}
      hitlValue={hitl}
      resetContextOnQueueAcceptance={false}
      deepAgentsState={state.deepAgentsState}
      activities={activities}
      dataUI={DATA_UI}
      failedRunId={blocksInputRetry(failureReason) ? undefined : currentFailure}
      partialOutput={
        state.partialOutput === undefined ? matchingNotice?.partialOutput : state.partialOutput
      }
      messageQueue={
        threadProps.readOnlyConversation || isDedicated || props.enableMessageQueue === false
          ? undefined
          : messageQueue
      }
      retryFailedInput={retryFailedInput}
      wrapThread={(children) => (
        <AgUiSubagentRuntimeProvider
          conversationId={conversationId}
          allowLegacyDetails={isDedicated ? false : undefined}
          publicChildren={state.subagents}
          activities={state.activities}
          links={state.messageLinks}
        >
          <AgUiActivityProvider
            physicalRunId={state.physicalRunId}
            conversationId={conversationId}
            activities={state.activities}
            links={state.messageLinks}
          >
            <AgUiFollowupCompletionContext.Provider value={state.followupRunId}>
              <AgUiInboxMessageContext.Provider value={state.liveInboxIds}>
                <AgUiSteerMessageContext.Provider value={state.liveSteerIds}>
                  <AgUiChatActionContext.Provider value={actions}>
                    <CanceledRunSummaryContext.Provider value={canceledSummary}>
                      {children}
                    </CanceledRunSummaryContext.Provider>
                  </AgUiChatActionContext.Provider>
                </AgUiSteerMessageContext.Provider>
              </AgUiInboxMessageContext.Provider>
            </AgUiFollowupCompletionContext.Provider>
          </AgUiActivityProvider>
        </AgUiSubagentRuntimeProvider>
      )}
    />
  )
}
