'use client'
import { useMoldyAgUiActivities } from '@/lib/ag-ui/activity-context'
import { useMainBinding } from '@/lib/ag-ui/main-conversation'
import { useChatConversationId } from './conversation-context'
import { MessageGateReview } from '@/features/guardrails/components/gate-review'
import { ModelReconnect } from '@/components/model/model-reconnect'

import { Suspense, useContext } from 'react'
import { MessagePrimitive, useAuiState } from '@assistant-ui/react'
import { AgUiChatActionContext } from '@/lib/ag-ui/chat-action-context'
import {
  AgUiInboxMessageContext,
  AgUiSteerMessageContext,
  steeredAnswerPosition,
  isSteerBubble,
  mayDisplayUserInput,
  storedChatMessageId,
  wireChatMessageId,
} from '@/lib/ag-ui/chat-message-identity'
import { AlertTriangleIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { AgentAvatar } from '@/components/agent/agent-avatar'
import { UserAvatar } from '@/components/auth/UserAvatar'
import { UserMessageAttachments } from '@/components/chat/message-attachments'
import { StreamingMessageLoadingIndicator } from '@/components/chat/assistant-message-loading'
import { TokenUsagePopover } from '@/components/chat/token-usage-popover'
import { BranchPicker } from '@/components/chat/assistant-branch-picker'
import {
  BuilderAssistantMessage,
  BuilderAssistantMessageParts,
  BuilderMessageFallback,
  BuilderUserEditComposer,
  BuilderUserMessage,
} from '@/components/chat/assistant-builder-overrides'
import {
  CopyButton,
  EditButton,
  FeedbackButtons,
  MessageMetaRow,
  MessageTimestamp,
  PinSummaryButton,
  RegenerateButton,
  RetryButton,
  UserMessageEditor,
} from '@/components/chat/assistant-message-actions'
import {
  AssistantArtifactCards,
  AssistantCompactionMarker,
} from '@/components/chat/assistant-message-artifacts'
import { UnconfirmedEffectContext } from './context/unconfirmed-effect'
import { MessageEvidence } from './context/document-evidence'
import { AssistantMessageParts } from '@/components/chat/assistant-message-parts'
import { MessageRunSummary } from '@/components/chat/run-summary'
import { FailedRunConnectionCard } from '@/components/chat/connection/failed-run-connection-card'
import { SkippedConnectionCard } from '@/components/chat/connection/skipped-connection-card'
import type { ConnectionRequirement } from '@/lib/chat/connection-requirement'
import { useAssistantThreadDynamicContext } from '@/components/chat/assistant-thread-context'
import type { TerminalNoticeStatus } from '@/lib/chat/run-terminal-notice'
import { blocksInputRetry, type RecoveryErrorCode } from '@/lib/chat-runs/recovery-error'
import { quotedResourcesFromText } from '@/lib/chat/context/quoted-resource-message'
import { QuotedResourceMessage } from '@/components/chat/side-chat/quoted-resource-message'
import { MessageOrigin } from './message-origin'
import { InboxMessageNote } from '@/components/chat/inbox-message-note'
import { parseInboxMessage } from '@/lib/chat/inbox-message'

function useTranscriptAnchor() {
  const agUi = useContext(AgUiChatActionContext)
  const storedId = useAuiState((s) =>
    agUi && s.message ? storedChatMessageId(s.message) : s.message?.id,
  )
  const wireId = useAuiState((s) => (agUi && s.message ? wireChatMessageId(s.message) : undefined))
  return { messageId: storedId ?? wireId, wireId, storedId }
}

function UserMessage() {
  const policyVersion = useContext(AgUiChatActionContext)?.outputPolicyVersion
  const visible = useAuiState((s) => mayDisplayUserInput(s.message, policyVersion))
  return visible ? <VisibleUserMessage /> : null
}

function UserReferenceLabels() {
  const t = useTranslations('chat.resourceContext')
  const conversationId = useChatConversationId()
  const main = useMainBinding(conversationId ?? '')
  const activity = useMoldyAgUiActivities()
  const wire = useAuiState((s) => wireChatMessageId(s.message))
  if (!main || !activity || conversationId !== activity.conversationId) return null
  const labels = activity.references.get(wire)
  if (!labels?.length) return null
  return (
    <ul className="mt-1.5 flex max-w-full flex-wrap justify-end gap-1.5">
      {labels.map((item, index) => (
        <li
          key={index}
          className="max-w-full rounded-lg border bg-muted/40 px-2 py-1 text-xs wrap-anywhere"
        >
          <span className="text-muted-foreground">{t(item.kind)}</span> <bdi>{item.label}</bdi>
          {item.kind === 'artifact' && ` v${item.version}`}
        </li>
      ))}
    </ul>
  )
}

function VisibleUserMessage() {
  const {
    isBuilder,
    enableBranchActions = true,
    readOnlyConversation,
    showMessageTimestamp,
    user,
  } = useAssistantThreadDynamicContext()
  const { messageId, wireId } = useTranscriptAnchor()
  const t = useTranslations('chat.runSteer')
  const liveSteerIds = useContext(AgUiSteerMessageContext)
  const isSteer = useAuiState((s) => isSteerBubble(s.message, liveSteerIds))
  const text = useAuiState((s) =>
    s.message.content
      .filter((part) => part.type === 'text')
      .map((part) => part.text)
      .join('\n'),
  )
  const quotedResources = quotedResourcesFromText(text)
  const inboxIds = useContext(AgUiInboxMessageContext)
  const fromInbox = useAuiState((s) => s.message.metadata?.custom?.isInboxInput === true)
  const automatic = useAuiState((s) => s.message.metadata?.custom?.isGoalFollowup === true)
  if (automatic)
    return (
      <p
        className="py-2 text-center text-xs text-muted-foreground"
        data-moldy-message-id={messageId}
      >
        {t('goalFollowup')}
      </p>
    )
  const isInboxMessage =
    fromInbox || (wireId && inboxIds.has(wireId)) || (messageId && inboxIds.has(messageId))
  const origin =
    !isBuilder && !readOnlyConversation && user?.id ? (
      <MessageOrigin owner={user.id} ids={[wireId, messageId]} />
    ) : null
  if (isInboxMessage) {
    return (
      <div
        className="flex min-w-0 flex-col"
        data-moldy-message-id={messageId}
        data-moldy-wire-message-id={wireId !== messageId ? wireId : undefined}
        data-moldy-message-role="user"
        tabIndex={-1}
      >
        {origin}
        <InboxMessageNote
          message={parseInboxMessage(text)}
          fallbackText={text}
          showOrigin={!origin}
        />
      </div>
    )
  }
  const metaRow = (
    <MessageMetaRow>
      {enableBranchActions && !readOnlyConversation && <BranchPicker />}
      {enableBranchActions && !readOnlyConversation && !isSteer && <EditButton />}
      <CopyButton />
      {showMessageTimestamp && <MessageTimestamp />}
    </MessageMetaRow>
  )
  if (isBuilder) {
    return (
      <Suspense fallback={<BuilderMessageFallback />}>
        <BuilderUserMessage metaRow={metaRow} messageId={messageId} wireId={wireId} />
      </Suspense>
    )
  }
  if (quotedResources)
    return (
      <>
        {origin}
        <QuotedResourceMessage quotes={quotedResources} />
      </>
    )
  return (
    <div
      className="group relative flex justify-end gap-3"
      data-moldy-message-id={messageId}
      data-moldy-wire-message-id={wireId !== messageId ? wireId : undefined}
      data-moldy-message-role="user"
      tabIndex={-1}
    >
      <div className="flex w-full max-w-[80%] flex-col items-end">
        {origin}
        {isSteer && <span className="text-xs text-muted-foreground">{t('bubbleLabel')}</span>}
        <div
          className="moldy-chat-bubble-user px-4 py-2.5 text-sm leading-relaxed"
          data-chat-quote-text
        >
          <MessagePrimitive.Content />
        </div>
        {!isSteer && !readOnlyConversation && <UserReferenceLabels />}
        <UserMessageAttachments />
        {!isSteer && !readOnlyConversation && (
          <MessageGateReview messageId={messageId} wireId={wireId} />
        )}
        {metaRow}
      </div>
      <UserAvatar user={user} size="sm" />
    </div>
  )
}

function UserEditComposer() {
  const { isBuilder, user } = useAssistantThreadDynamicContext()
  if (isBuilder) {
    return (
      <Suspense fallback={<BuilderMessageFallback />}>
        <BuilderUserEditComposer />
      </Suspense>
    )
  }
  return (
    <div className="flex justify-end gap-3">
      <div className="flex w-full max-w-[80%] flex-col items-end">
        <UserMessageEditor />
      </div>
      <UserAvatar user={user} size="sm" />
    </div>
  )
}

function AssistantMessage() {
  const {
    activities,
    agentImagePublicAsset,
    agentImageUrl,
    agentName,
    builderAgentSubtitle,
    deepAgentsState,
    isBuilder,
    enableBranchActions = true,
    readOnlyConversation,
    showMessageTimestamp,
  } = useAssistantThreadDynamicContext()
  const { messageId, wireId, storedId } = useTranscriptAnchor()
  const tChat = useTranslations('chat')
  const terminalNotice = useAuiState(
    (s) =>
      (s.message?.metadata as { custom?: { terminalNotice?: TerminalNoticeStatus } } | undefined)
        ?.custom?.terminalNotice,
  )
  const connectionText = useTranslations('model.connection')
  const providerFailure = useAuiState((s) => s.message?.metadata?.custom?.providerFailure)
  const unconfirmedEffect = useAuiState(
    (s) => s.message?.metadata?.custom?.unconfirmedEffect === true,
  )
  const recoveryError = useAuiState(
    (s) => s.message?.metadata?.custom?.recoveryError as RecoveryErrorCode | undefined,
  )
  const connection = useAuiState(
    (s) => s.message?.metadata?.custom?.connection as readonly ConnectionRequirement[] | undefined,
  )
  const connectionSkipped = useAuiState(
    (s) =>
      s.message?.metadata?.custom?.connectionSkipped as
        | readonly ConnectionRequirement[]
        | undefined,
  )
  const threadMessageId = useAuiState((s) => s.message?.id)
  const hasMessageContent = useAuiState((s) => Boolean(s.message?.content.length))
  const hasAnswer = useAuiState((s) =>
    s.message?.content.some((part) => part.type === 'text' && part.text.trim().length > 0),
  )
  const liveSteerIds = useContext(AgUiSteerMessageContext)
  const steer = useAuiState((s) => isSteerBubble(s.message, liveSteerIds))
  const position = useAuiState((s) =>
    steeredAnswerPosition(s.thread.messages, s.message.index, liveSteerIds),
  )
  if (steer) return <UserMessage />
  const isFailedNotice = terminalNotice === 'failed'
  const metaRow = isFailedNotice ? null : (
    <MessageMetaRow>
      {enableBranchActions && !readOnlyConversation && <BranchPicker />}
      <CopyButton />
      <PinSummaryButton />
      {enableBranchActions &&
        !readOnlyConversation &&
        !unconfirmedEffect &&
        position !== 'earlier' && <RegenerateButton />}
      <FeedbackButtons />
      {!position && <TokenUsagePopover />}
      {showMessageTimestamp && <MessageTimestamp />}
    </MessageMetaRow>
  )
  if (isBuilder) {
    return (
      <Suspense fallback={<BuilderMessageFallback />}>
        <BuilderAssistantMessage metaRow={metaRow} agentSubtitle={builderAgentSubtitle}>
          <StreamingMessageLoadingIndicator
            activities={activities}
            deepAgentsState={deepAgentsState}
          />
          <UnconfirmedEffectContext.Provider value={unconfirmedEffect}>
            <BuilderAssistantMessageParts />
          </UnconfirmedEffectContext.Provider>
        </BuilderAssistantMessage>
      </Suspense>
    )
  }
  const failedNotice = isFailedNotice ? (
    <div className="moldy-status-surface moldy-status-danger flex items-start gap-2 rounded-lg px-3 py-2.5 leading-normal">
      <AlertTriangleIcon className="mt-0.5 size-4 shrink-0" />
      <div className="moldy-chat-failed-notice-content min-w-0 flex-1 space-y-2">
        {providerFailure === 'llm_credential_required' ? (
          <>
            <p>{connectionText('expired')}</p>
            {!readOnlyConversation && <ModelReconnect />}
          </>
        ) : hasMessageContent ? (
          <AssistantMessageParts />
        ) : (
          <p className="break-keep">
            {tChat(
              providerFailure === 'provider_budget_exceeded'
                ? 'page.providerBudget'
                : providerFailure === 'provider_timeout'
                  ? 'page.providerTimeout'
                  : recoveryError
                    ? `page.recovery.${recoveryError}`
                    : 'page.runFailed',
            )}
          </p>
        )}
        <MessageRunSummary />
        {!readOnlyConversation &&
          providerFailure !== 'provider_budget_exceeded' &&
          !blocksInputRetry(recoveryError) && <RetryButton />}
      </div>
    </div>
  ) : null
  return (
    <div
      className="group relative flex gap-3"
      data-moldy-message-id={messageId}
      data-moldy-wire-message-id={wireId !== messageId ? wireId : undefined}
      data-moldy-message-role="assistant"
      tabIndex={-1}
    >
      <AgentAvatar
        imageUrl={agentImageUrl ?? null}
        name={agentName ?? tChat('defaultAgentName')}
        size="sm"
        publicAsset={agentImagePublicAsset}
      />
      <div className="min-w-0 flex-1">
        {isFailedNotice ? (
          connection?.length && threadMessageId && !readOnlyConversation ? (
            <FailedRunConnectionCard
              messageId={threadMessageId}
              requirements={connection}
              fallback={failedNotice}
            >
              <MessageRunSummary />
            </FailedRunConnectionCard>
          ) : (
            failedNotice
          )
        ) : (
          <>
            <UnconfirmedEffectContext.Provider value={unconfirmedEffect}>
              <AssistantMessageParts />
            </UnconfirmedEffectContext.Provider>
            <AssistantArtifactCards />
            {!readOnlyConversation && hasAnswer && storedId && (
              <MessageEvidence messageId={storedId} />
            )}
            <AssistantCompactionMarker />
            {!!connectionSkipped?.length && !readOnlyConversation && (
              <SkippedConnectionCard requirements={connectionSkipped} />
            )}
            {position !== 'earlier' && <MessageRunSummary showTokenUsage={position === 'final'} />}
          </>
        )}
        <StreamingMessageLoadingIndicator
          actor={agentName ?? tChat('defaultAgentName')}
          activities={activities}
          deepAgentsState={deepAgentsState}
        />
        {metaRow}
      </div>
    </div>
  )
}

export const ASSISTANT_THREAD_MESSAGE_COMPONENTS = {
  UserMessage,
  UserEditComposer,
  AssistantMessage,
} as const
