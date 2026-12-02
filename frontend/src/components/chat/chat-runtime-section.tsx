'use client'

import { useCallback, useMemo, useState, type ReactNode } from 'react'
import dynamic from 'next/dynamic'
import type { ThreadRenderProps } from './chat-runtime-frame'
import type { AttachmentAdapter, FeedbackAdapter } from '@assistant-ui/react'
import type { ConversationChatPreset } from './chat-presets'
import { currentOrgScope } from '@/lib/org-scope/org-scope-signal'
import { useBrowserDictation } from '@/components/chat/use-browser-dictation'
import type { ConversationRun, Message, MessagesEnvelope } from '@/lib/types'
import type { User } from '@/lib/types/user'
import type { ConversationRuntimeStatus } from '@/lib/stores/chat-navigator-store'
import type { ChatCommandActions } from '@/lib/chat/commands/chat-command-types'
import type { SkillBrief } from '@/lib/types'

const AgUiRuntimeSection = dynamic(
  () => import('./ag-ui-runtime-section').then((module) => module.AgUiRuntimeSection),
  { ssr: false },
)

export interface ChatRuntimeSectionProps {
  readonly chatPreset?: ConversationChatPreset
  readonly readOnlyConversation?: boolean
  readonly compact?: boolean
  readonly threadHeader?: ReactNode
  readonly activeConversationId: string
  readonly activeRun: ConversationRun | null
  readonly agentId: string
  readonly agentImageUrl?: string | null
  readonly agentName?: string
  readonly attachmentAdapter?: AttachmentAdapter
  /** Composer 위 커스텀 힌트 (스킬 빌더 "예시로 시험" 등). */
  readonly composerHint?: ReactNode
  readonly enableMessageQueue?: boolean
  readonly enableRunSteer?: boolean
  readonly emptyContent: ReactNode
  readonly feedbackAdapter?: FeedbackAdapter
  readonly latestRun: ConversationRun | null
  readonly messages: Message[]
  readonly modelName?: string
  /** 메인 v3 채팅 컴포저에 컨텍스트 창 사용량 게이지 표시. */
  readonly showContextGauge?: boolean
  /** 컨텍스트 게이지 한도(agent.model.context_window). null이면 비활성. */
  readonly contextWindow?: number | null
  readonly onRuntimeStatusChange: (status: ConversationRuntimeStatus) => void
  readonly onBeforeNewMessage?: () => void
  readonly onNewMessageAccepted?: () => void
  readonly onHistoryDisplay?: (
    conversationId: string,
    display: MessagesEnvelope | null | undefined,
  ) => void
  readonly onStreamEnd: (didMutate: boolean) => void
  readonly user?: User | null
  readonly commandActions?: ChatCommandActions
  readonly linkedSkills?: readonly SkillBrief[]
}

export function ChatRuntimeSection({
  chatPreset,
  readOnlyConversation,
  compact,
  threadHeader,
  activeConversationId,
  activeRun,
  agentId,
  agentImageUrl,
  agentName,
  attachmentAdapter,
  composerHint,
  enableMessageQueue,
  enableRunSteer = false,
  emptyContent,
  feedbackAdapter,
  latestRun,
  messages,
  modelName,
  showContextGauge,
  contextWindow,
  onRuntimeStatusChange,
  onBeforeNewMessage,
  onNewMessageAccepted,
  onHistoryDisplay,
  onStreamEnd,
  user,
  commandActions,
  linkedSkills,
}: ChatRuntimeSectionProps) {
  const dictation = useBrowserDictation()
  const [acceptedSubmission, setAcceptedSubmission] = useState(0)
  const handleNewMessageAccepted = useCallback(() => {
    setAcceptedSubmission((current) => current + 1)
    onNewMessageAccepted?.()
  }, [onNewMessageAccepted])
  const threadProps = useMemo<ThreadRenderProps>(
    () => ({
      chatPreset,
      compact,
      readOnlyConversation,
      threadHeader,
      agentImageUrl,
      agentName,
      composerHint,
      enableRunSteer,
      conversationId: activeConversationId ?? undefined,
      contextWindow,
      dictationAvailability: dictation.availability,
      emptyContent,
      modelName,
      showContextGauge,
      user,
      commandActions,
      linkedSkills,
      retryLastFailedRunId: latestRun?.status === 'failed' ? latestRun.id : undefined,
      // A delayed run-query refresh must not clear quotes added to the next draft.
      resourceContextResetKey: `${activeConversationId}:${acceptedSubmission}`,
      onDictationStart: dictation.resetFailure,
    }),
    [
      chatPreset,
      compact,
      readOnlyConversation,
      threadHeader,
      activeConversationId,
      agentImageUrl,
      agentName,
      composerHint,
      enableRunSteer,
      contextWindow,
      dictation.availability,
      dictation.resetFailure,
      emptyContent,
      modelName,
      showContextGauge,
      user,
      commandActions,
      linkedSkills,
      latestRun?.id,
      latestRun?.status,
      acceptedSubmission,
    ],
  )

  return (
    <AgUiRuntimeSection
      key={`${currentOrgScope().generation}:${activeConversationId}`}
      agentId={agentId}
      attachmentAdapter={attachmentAdapter}
      conversationId={activeConversationId}
      dictationAdapter={dictation.adapter}
      feedbackAdapter={feedbackAdapter}
      enableMessageQueue={enableMessageQueue}
      onBeforeNewMessage={onBeforeNewMessage}
      onNewMessageAccepted={handleNewMessageAccepted}
      onHistoryDisplay={onHistoryDisplay}
      onRuntimeStatusChange={onRuntimeStatusChange}
      onStreamEnd={onStreamEnd}
      serverActiveRunId={activeRun?.id}
      unsteerableRunId={activeRun?.steer_enabled === false ? activeRun.id : null}
      serverLatestRun={latestRun}
      serverMessages={messages}
      threadProps={threadProps}
    />
  )
}
