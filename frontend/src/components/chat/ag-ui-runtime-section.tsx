'use client'

import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { usageQueryKeys } from '@/lib/query-keys/usage'
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { AttachmentAdapter, DictationAdapter, FeedbackAdapter } from '@assistant-ui/react'
import { useAgUiRuntime, type AgUiInterrupt } from '@assistant-ui/react-ag-ui'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import {
  conversationGateFailure,
  type ConversationGateNotice,
} from '@/lib/chat-runs/conversation-gate-error'
import { webComposerContext } from '@/lib/ag-ui/web-command-id'
import { currentAgUiApprovalKey } from '@/lib/ag-ui/approval-admission'
import { AgUiActivityProvider } from '@/lib/ag-ui/activity-context'
import { MOLDY_AG_UI_DATA_UI } from '@/lib/ag-ui/activity-data-ui'
import { useMoldyAgUiActivityEffects } from '@/lib/ag-ui/activity-effects'
import { mergeAgUiRunActivities } from '@/lib/ag-ui/activity-native-summary'
import { toMoldyRunActivities } from '@/lib/ag-ui/activity-projection'
import { AgUiFollowupCompletionContext } from '@/lib/ag-ui/followup-completion-context'
import { AgUiInboxMessageContext, AgUiSteerMessageContext } from '@/lib/ag-ui/chat-message-identity'
import { ConversationActions } from '@/lib/ag-ui/chat-action-context'
import { agUiAttachmentAdapter, agUiFeedbackAdapter } from '@/lib/ag-ui/chat-adapters'
import { useAgUiChatActions } from '@/lib/ag-ui/chat-actions'
import { useAgUiHitlActions } from '@/lib/ag-ui/chat-actions-interrupts'
import { PreparedImages } from '@/components/approvals/prepared-images'
import { BlockedMainEdit, LocalSendIssue } from './failed-message-retry'
import type { LocalSendFailure } from '@/lib/ag-ui/moldy-agent'
import { useChatSession } from '@/lib/ag-ui/use-chat-session'
import { useCanceledRunSummary } from '@/lib/ag-ui/use-canceled-run-summary'
import { useDurableAgUiHistory } from '@/lib/ag-ui/use-durable-ag-ui-history'
import { ALL_DATA_UI } from '@/lib/chat/data-ui'
import { blocksInputRetry } from '@/lib/chat-runs/recovery-error'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import { withholdConversationTitle } from '@/lib/hooks/use-conversation-title'
import { terminalRunNotice } from '@/lib/chat/run-terminal-notice'
import { AgUiSubagentRuntimeProvider } from '@/lib/chat/langgraph-runtime/subagent-runtime'
import type { ConversationRuntimeStatus } from '@/lib/stores/chat-navigator-store'
import type { ConversationRun, Message, MessagesEnvelope } from '@/lib/types'
import { AgUiChildPendingForms } from './ag-ui-child-pending-forms'
import { useUnconfirmedWriteAnnouncement } from './ag-ui-write-announcement'
import { supportsConversationCommands } from './chat-presets'
import { RuntimeFrame, type ThreadRenderProps } from './chat-runtime-frame'
import { CanceledRunSummaryContext } from './run-summary'

import {
  StartConnectionCard,
  StartConnectionComposerContext,
  useStartConnectionCard,
} from '@/components/chat/connection/start-connection-card'
import { ConnectionCardsArea } from '@/components/chat/connection/connection-cards-area'
import { ConnectionWaitCards } from '@/components/chat/connection/connection-wait-card'
import {
  ConnectionWaitContext,
  composerConnectionWaits,
  useConnectionWaits,
} from '@/components/chat/connection/use-connection-waits'
import { BudgetNotice } from '@/components/usage/member-budget'
import type { BudgetRecovery } from '@/lib/types/usage'

const DATA_UI = [...ALL_DATA_UI, ...MOLDY_AG_UI_DATA_UI] as const

interface AgUiRuntimeSectionProps {
  readonly agentId: string
  readonly attachmentAdapter?: AttachmentAdapter
  readonly conversationId: string
  readonly dictationAdapter?: DictationAdapter
  readonly feedbackAdapter?: FeedbackAdapter
  readonly onBeforeNewMessage?: () => void
  readonly onNewMessageAccepted?: () => void
  readonly onHistoryDisplay?: (
    conversationId: string,
    display: MessagesEnvelope | null | undefined,
  ) => void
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
  const gateNotice = useTranslations('chat.page.recovery')
  const [submissionNotice, setSubmissionNotice] = useState<ConversationGateNotice>()
  const [blockedDraft, setBlockedDraft] = useState<{ text: string; quota: boolean }>()
  const [failures, setFailures] = useState<LocalSendFailure[]>([])
  const [retrying, setRetrying] = useState(false)
  const [denial, setDenial] = useState<BudgetRecovery>()
  const clearConnectionCard = useRef<() => void>(() => {})
  const clearEndedWaits = useRef<() => void>(() => {})
  const connectionRerunFailed = useRef<() => void>(() => {})
  const { agent, session } = useChatSession({
    ...props,
    gateNotice,
    onQuotaDenied: setDenial,
    onMainBlocked: isDedicated
      ? undefined
      : (text, reason) => setBlockedDraft({ text, quota: reason === 'quota' }),
    onBranchConflict: () => toast.message(t('branchConflict')),
    onBeforeNewMessage: () => {
      setBlockedDraft(undefined)
      setSubmissionNotice(undefined)
      setDenial(undefined)
      props.onBeforeNewMessage?.()
    },
    onSendFailure: isDedicated
      ? undefined
      : (failure) =>
          setFailures((current) => [...current.filter((item) => item.id !== failure.id), failure]),
    onNewMessageAccepted: () => {
      setBlockedDraft(undefined)
      setDenial(undefined)
      setSubmissionNotice(undefined)
      clearConnectionCard.current()
      clearEndedWaits.current()
      props.onNewMessageAccepted?.()
    },
  })
  const readSnapshot = useCallback(
    (signal?: AbortSignal) => agent.readSnapshot({ signal }),
    [agent],
  )
  const state = useSyncExternalStore(session.subscribe, session.getSnapshot, session.getSnapshot)
  const queryClient = useQueryClient()
  const previousPolicy = useRef<{ session: typeof session; version: string | null } | null>(null)
  const historyWasWithheld = useRef(false)
  const policyVersion = state.snapshot ? (state.snapshot.outputPolicyVersion ?? null) : undefined
  const historyWithheld = state.readPaused || state.readDenied
  useLayoutEffect(() => {
    if (historyWithheld) {
      queueMicrotask(() => {
        setFailures([])
        setBlockedDraft(undefined)
      })
      historyWasWithheld.current = true
      if (state.readDenied) previousPolicy.current = null
      return withholdConversationTitle(queryClient, agentId, conversationId)
    }
    if (policyVersion === undefined) return
    const previous = previousPolicy.current
    const samePolicy = previous?.session === session && previous.version === policyVersion
    const recovered = historyWasWithheld.current
    previousPolicy.current = { session, version: policyVersion }
    historyWasWithheld.current = false
    if (!recovered && (samePolicy || (!previous && policyVersion === null))) return

    if (previous && !samePolicy) queueMicrotask(() => setBlockedDraft(undefined))
    void queryClient.resetQueries({ queryKey: conversationQueryKeys.prefix(conversationId) })
    for (const queryKey of [conversationKeys.list(agentId), conversationKeys.globalPagesRoot]) {
      if (recovered && samePolicy) void queryClient.invalidateQueries({ queryKey })
      else void queryClient.resetQueries({ queryKey })
    }
  }, [
    agentId,
    conversationId,
    historyWithheld,
    policyVersion,
    queryClient,
    session,
    state.readDenied,
  ])
  const adapters = useMemo(
    () => ({
      history: session.history,
      attachments: props.attachmentAdapter && agUiAttachmentAdapter(props.attachmentAdapter),
      feedback: props.feedbackAdapter && agUiFeedbackAdapter(props.feedbackAdapter, readSnapshot),
      dictation: props.dictationAdapter,
    }),
    [session, readSnapshot, props.attachmentAdapter, props.feedbackAdapter, props.dictationAdapter],
  )
  const [answerPending, setAnswerPending] = useState(false)
  const runtime = useAgUiRuntime({
    agent,
    getRunContext:
      !threadProps.chatPreset || threadProps.chatPreset === 'conversation'
        ? webComposerContext
        : undefined,
    onError: (error) => {
      const gate = 'code' in error && conversationGateFailure(error.code)
      if (gate) setSubmissionNotice(gate.notice)
      connectionRerunFailed.current()
    },
    adapters,
    resumeTranscript: 'appended',
    showThinking: false,
    autoCancelPendingToolCalls: false,
    unstable_enableMessageQueue: false,
    isSendDisabled:
      retrying ||
      answerPending ||
      props.sendDisabled ||
      threadProps.readOnlyConversation ||
      state.readDenied ||
      !state.snapshot,
  })
  useLayoutEffect(() => {
    const sync = () => setAnswerPending(runtime.unstable_getPendingInterrupts().length > 0)
    sync()
    return runtime.thread.subscribe(sync)
  }, [runtime])

  const [claimedRunId, setClaimedRunId] = useState<string | null>(null)
  const { onStreamEnd, onRuntimeStatusChange } = props
  const onSettled = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: usageQueryKeys.personal })
    onStreamEnd(false)
  }, [queryClient, onStreamEnd])
  const [refreshRevision, setRefreshRevision] = useState(0)
  const refreshPending = useCallback(() => setRefreshRevision((value) => value + 1), [])
  const isRunning = useDurableAgUiHistory({
    refreshRevision,
    runtime,
    session,
    conversationId,
    agent,
    readOnly: threadProps.readOnlyConversation,
    waitForInputReceipt: !isDedicated,
    onSettled,
    serverActiveRunId: state.snapshot?.display
      ? claimedRunId
      : (props.serverActiveRunId ?? claimedRunId),
  })
  const loadOlderHistory = useCallback(
    async (all = false) => {
      const { olderCursor, snapshot } = session.getSnapshot()
      if (!olderCursor || runtime.thread.getState().isRunning || agent.isRunning) return false
      try {
        const repo = await session.expandHistory(all ? undefined : olderCursor)
        if (runtime.thread.getState().isRunning || agent.isRunning) return false
        if (
          snapshot &&
          snapshot.outputPolicyVersion !== session.getSnapshot().snapshot?.outputPolicyVersion
        )
          runtime.thread.unstable_notifySessionReset()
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

  const waitQueue = useRef<{ refresh: () => Promise<void> } | null>(null)
  const waitQueueRefresh = useMemo(
    () => ({ refresh: () => waitQueue.current?.refresh() ?? Promise.resolve() }),
    [],
  )
  const connectionWaits = useConnectionWaits({
    conversationId,
    snapshotWaits: state.snapshot?.connectionWaits,
    runtime,
    messageQueue: waitQueueRefresh,
    onClaimedRun: setClaimedRunId,
    onRunCanceled: refreshPending,
    running: isRunning,
  })
  const { actions, messageQueue, retryFailedInput } = useAgUiChatActions({
    agent,
    conversationId,
    attachmentAdapter: adapters.attachments,
    activeRunId: state.activeRunId,
    activePhysicalRunId: state.physicalRunId,
    runtimeIsRunning: isRunning,
    conversationCommandsEnabled: !isDedicated,
    historyPending: !isDedicated && !state.snapshot,
    queueEnabled:
      !isDedicated && !threadProps.readOnlyConversation && props.enableMessageQueue !== false,
    outputPolicyVersion: policyVersion ?? (isDedicated ? undefined : null),
    onClaimedRun: setClaimedRunId,
    connectionWaits: connectionWaits.waits,
    connectionWaitStore: connectionWaits.store,
  })
  useLayoutEffect(() => {
    waitQueue.current = messageQueue
  }, [messageQueue])
  const retryInputById = useCallback(
    async (inputId: string) => {
      const find = () => messageQueue.getSnapshot().items.find((input) => input.id === inputId)
      let input = find()
      if (!input) {
        await messageQueue.refresh()
        input = find()
      }
      if (!input) throw new Error('The failed input is no longer listed.')
      await retryFailedInput(input)
    },
    [messageQueue, retryFailedInput],
  )
  const connection = useStartConnectionCard({
    conversationId,
    runtime,
    retryInput: retryInputById,
  })
  useLayoutEffect(() => {
    clearConnectionCard.current = connection.clear
    connectionRerunFailed.current = connection.rerunFailed
  }, [connection.clear, connection.rerunFailed])
  useLayoutEffect(() => {
    clearEndedWaits.current = connectionWaits.store.dismissEnded
  }, [connectionWaits.store])
  const interruptRunId = state.snapshot?.physicalInterruptRunId ?? null
  const waitScope = useMemo(
    () => ({ store: connectionWaits.store, interruptRunId }),
    [connectionWaits.store, interruptRunId],
  )
  const getReadyBatchKey = useCallback(
    (pending: readonly AgUiInterrupt[]) =>
      threadProps.readOnlyConversation
        ? null
        : currentAgUiApprovalKey(conversationId, session.getSnapshot(), pending),
    [conversationId, session, threadProps.readOnlyConversation],
  )
  const { onUnconfirmedWrite, announcement } = useUnconfirmedWriteAnnouncement(session, state)
  const hitl = useAgUiHitlActions({
    runtime,
    conversationId,
    agentId,
    getReadyBatchKey,
    refreshPending,
    onUnconfirmedWrite,
  })
  const activityRunId = state.physicalRunId ?? state.lastTerminalPhysicalRunId
  const protectedSnapshot = Boolean(state.snapshot?.outputPolicyVersion)
  const latestRun = protectedSnapshot
    ? (state.snapshot?.display?.latest_run ?? null)
    : props.serverLatestRun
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
    nativeActivities: state.readDenied || state.readPaused ? undefined : state.nativeActivities,
    liveActivityIds: state.liveActivityIds,
    serverMessages:
      state.snapshot && !state.readDenied
        ? protectedSnapshot
          ? state.snapshot.display?.messages
          : serverMessages
        : undefined,
  })

  const canceledSummary = useCanceledRunSummary(conversationId, state, latestRun)
  if (state.readDenied) {
    return (
      <p role="alert" className="p-4 text-sm text-muted-foreground">
        {t('historyUnavailable')}
      </p>
    )
  }
  if (state.readPaused) {
    return (
      <p role="status" className="p-4 text-sm text-muted-foreground">
        {t(state.keysUnavailable ? 'historyKeysUnavailable' : 'historyReadPaused')}
      </p>
    )
  }

  const fallbackNotice = latestRun && terminalRunNotice(latestRun)
  const currentFailure = state.failedPhysicalRunId ?? undefined
  const matchingNotice = fallbackNotice?.id === currentFailure ? fallbackNotice : null
  const failureReason = state.recoveryError ?? matchingNotice?.recoveryError
  const selectedRun = state.snapshot?.selectedPhysicalRunId
  const selectedFailureNotice =
    !!currentFailure &&
    currentFailure === activityRunId &&
    (!selectedRun || currentFailure === selectedRun) &&
    !state.activeRunId &&
    (failureReason === 'model_refused' ||
      failureReason?.startsWith('gate_') ||
      failureReason?.startsWith('skill_'))
      ? failureReason
      : undefined
  const tip = state.snapshot?.activeTipMessageId
  const stopped =
    !isRunning && state.snapshot?.messageLinks.find((link) => link.messageId === tip)?.quotaStop
  const quota = denial ?? stopped
  const showLocalActions =
    !historyWithheld && !isDedicated && !threadProps.readOnlyConversation && !!state.snapshot
  const actionsDisabled =
    retrying ||
    isRunning ||
    !!props.sendDisabled ||
    !!state.activeRunId ||
    !!state.interrupts.length
  const editableDraft =
    showLocalActions && (blockedDraft?.quota || submissionNotice === 'gate_blocked')
      ? blockedDraft
      : undefined
  const visibleFailureNotice = editableDraft
    ? undefined
    : (submissionNotice ?? selectedFailureNotice)
  const waitCards = threadProps.readOnlyConversation
    ? []
    : composerConnectionWaits(connectionWaits.waits, currentFailure ?? null)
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
        composerHint: (
          <>
            {(waitCards.length > 0 || connection.card) && (
              <ConnectionCardsArea>
                <ConnectionWaitCards
                  store={connectionWaits.store}
                  waits={waitCards}
                  agentId={agentId}
                  failedRunId={currentFailure ?? null}
                />
                {connection.card && (
                  <StartConnectionCard
                    key={connection.card.id}
                    card={connection.card}
                    agentId={agentId}
                    onResend={connection.resend}
                    onDismiss={connection.clear}
                  />
                )}
              </ConnectionCardsArea>
            )}
            {editableDraft && (
              <BlockedMainEdit
                text={editableDraft.text}
                reason={editableDraft.quota ? (denial ? 'budget' : 'limit') : 'gate'}
                disabled={actionsDisabled}
                dismiss={() => {
                  setBlockedDraft(undefined)
                  setSubmissionNotice(undefined)
                }}
              />
            )}
            {showLocalActions &&
              failures.map((failure) => (
                <LocalSendIssue
                  agentId={agentId}
                  key={failure.id}
                  failure={failure}
                  showText={policyVersion === null}
                  disabled={actionsDisabled}
                  setBusy={setRetrying}
                  dismiss={() => setFailures((list) => list.filter((item) => item !== failure))}
                  refresh={refreshPending}
                />
              ))}
            {state.activeRunId &&
              state.physicalRunId &&
              !historyWithheld &&
              !threadProps.readOnlyConversation &&
              !state.interrupts.length && (
                <PreparedImages key={state.physicalRunId} runId={state.physicalRunId} />
              )}
            {quota && <BudgetNotice budget={quota} />}
            {threadProps.composerHint}
          </>
        ),
        enableAttachments: Boolean(adapters.attachments),
        loadOlderHistory: state.olderCursor ? loadOlderHistory : undefined,
        olderHistoryDisabled: isRunning,
        emptyContent:
          failures.length || isStale || visibleFailureNotice || connection.card || waitCards.length
            ? false
            : threadProps.emptyContent,
        threadHeader: (
          <>
            {threadProps.threadHeader}
            {!threadProps.readOnlyConversation && announcement}
            {isStale && (
              <p role="status" className="px-4 py-2 text-sm text-muted-foreground">
                {tReconnect('stale')}
              </p>
            )}
            {visibleFailureNotice && (
              <p role="status" className="px-4 py-2 text-sm text-muted-foreground">
                {gateNotice(visibleFailureNotice)}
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
            latestRun?.steer_enabled === false &&
            latestRun.id === state.snapshot?.physicalInterruptRunId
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
                  <ConversationActions conversationId={conversationId} actions={actions}>
                    <StartConnectionComposerContext.Provider value={connection.composerSlot}>
                      <ConnectionWaitContext.Provider value={waitScope}>
                        <CanceledRunSummaryContext.Provider value={canceledSummary}>
                          {children}
                        </CanceledRunSummaryContext.Provider>
                      </ConnectionWaitContext.Provider>
                    </StartConnectionComposerContext.Provider>
                  </ConversationActions>
                </AgUiSteerMessageContext.Provider>
              </AgUiInboxMessageContext.Provider>
            </AgUiFollowupCompletionContext.Provider>
          </AgUiActivityProvider>
        </AgUiSubagentRuntimeProvider>
      )}
    />
  )
}
