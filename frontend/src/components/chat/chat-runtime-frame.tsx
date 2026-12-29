'use client'

import { useEffect, useSyncExternalStore, type ReactNode } from 'react'
import type { AssistantRuntime } from '@assistant-ui/react'
import type { AnyStream } from '@langchain/react'
import { GateReviewScope } from '@/features/guardrails/components/gate-review'
import type { AssistantThreadProps } from '@/components/chat/assistant-thread'
import { FailedMessageRetryProvider } from '@/components/chat/failed-message-retry'
import { ScopedSubagentRuntimeProvider } from '@/components/chat/delegated-child-tasks'
import type { HiTLContextValue } from '@/lib/chat/hitl-context'
import {
  ChatSteerTargetContext,
  type ChatSteerTarget,
} from '@/lib/hooks/use-conversation-run-steers'
import { ALL_DATA_UI } from '@/lib/chat/data-ui'
import { MoldyChatView } from './moldy-chat-view'
import type { ChatPresetName } from './chat-presets'
import { canRetryPartialOutput, type PartialModelOutput } from '@/lib/chat/partial-model-output'
import { ServerMessageQueueProvider } from '@/lib/chat/message-queue/server-message-queue-context'
import type {
  ConversationRunInput,
  ServerMessageQueueController,
} from '@/lib/chat/message-queue/server-message-queue-contract'
import { useFailedInputRetryAction } from '@/lib/chat/commands/failed-input-retry'

const EMPTY_SUBSCRIBE = (): (() => void) => () => {}
const EMPTY_QUEUE_SNAPSHOT = (): null => null

export type ThreadRenderProps = Pick<
  AssistantThreadProps,
  | 'agentImageUrl'
  | 'agentName'
  | 'readOnlyConversation'
  | 'composerHint'
  | 'composer'
  | 'transcriptLabel'
  | 'enableRunSteer'
  | 'enableAttachments'
  | 'conversationId'
  | 'contextWindow'
  | 'dictationAvailability'
  | 'emptyContent'
  | 'modelName'
  | 'showContextGauge'
  | 'user'
  | 'onDictationStart'
  | 'commandActions'
  | 'linkedSkills'
  | 'resourceContextResetKey'
  | 'compact'
  | 'threadHeader'
  | 'loadOlderHistory'
  | 'olderHistoryDisabled'
  | 'builderModelLabel'
  | 'builderAgentSubtitle'
> & {
  readonly chatPreset?: ChatPresetName
  readonly retryLastFailedRunId?: string
}

interface RuntimeFrameProps {
  readonly activities?: AssistantThreadProps['activities']
  readonly deepAgentsState?: AssistantThreadProps['deepAgentsState']
  readonly steerTarget?: ChatSteerTarget
  readonly hitlValue: HiTLContextValue
  readonly runtime: AssistantRuntime
  readonly failedRunId?: string
  readonly partialOutput?: PartialModelOutput | null
  readonly messageQueue?: ServerMessageQueueController
  readonly resetContextOnQueueAcceptance?: boolean
  readonly retryFailedInput?: (input: ConversationRunInput) => Promise<void>
  readonly dataUI?: AssistantThreadProps['dataUI']
  readonly wrapThread?: (children: ReactNode) => ReactNode
  readonly subagentStream?: AnyStream | null
  readonly threadProps: ThreadRenderProps
}

export function RuntimeFrame({
  activities,
  deepAgentsState,
  failedRunId: terminalFailedRunId,
  partialOutput,
  hitlValue,
  steerTarget,
  runtime,
  messageQueue,
  resetContextOnQueueAcceptance = true,
  retryFailedInput,
  subagentStream,
  dataUI = ALL_DATA_UI,
  wrapThread,
  threadProps,
}: RuntimeFrameProps) {
  const failedRunId = threadProps.readOnlyConversation ? undefined : terminalFailedRunId
  const queueSnapshot = useSyncExternalStore(
    messageQueue?.subscribe ?? EMPTY_SUBSCRIBE,
    messageQueue?.getSnapshot ?? EMPTY_QUEUE_SNAPSHOT,
    () => null,
  )
  useEffect(() => {
    if (!messageQueue || !failedRunId) return
    void messageQueue.refresh()
  }, [failedRunId, messageQueue])
  const operation = queueSnapshot?.lastOperation
  const queueAcceptanceKey =
    operation?.kind === 'queued' || operation?.kind === 'applied' ? operation.inputId : null
  const retryAction = useFailedInputRetryAction(
    queueSnapshot?.items ?? [],
    partialOutput === undefined || canRetryPartialOutput(partialOutput) ? failedRunId : undefined,
    retryFailedInput,
  )
  const retryLastFailedInput = partialOutput === undefined ? retryAction : undefined
  const {
    chatPreset = 'conversation',
    retryLastFailedRunId: _retryLastFailedRunId,
    ...assistantThreadProps
  } = threadProps
  void _retryLastFailedRunId

  return (
    <MoldyChatView
      preset={chatPreset}
      runtime={runtime}
      hitlValue={hitlValue}
      threadProps={{
        ...assistantThreadProps,
        commandActions: {
          ...assistantThreadProps.commandActions,
          retryLastFailedInput,
        },
        retryLastFailedInput,
        resourceContextResetKey:
          (resetContextOnQueueAcceptance ? queueAcceptanceKey : null) ??
          threadProps.resourceContextResetKey,
        activities,
        dataUI,
        deepAgentsState,
        showTokenBar: true,
        showMessageTimestamp: true,
        enableAttachments: assistantThreadProps.enableAttachments ?? false,
        enableMessageQueue: Boolean(messageQueue),
      }}
      wrapThread={(thread) => {
        const content = (
          <FailedMessageRetryProvider value={{ failedRunId, partialOutput, retryAction }}>
            {chatPreset === 'conversation' &&
            threadProps.user?.id &&
            threadProps.conversationId &&
            !threadProps.readOnlyConversation ? (
              <GateReviewScope
                userId={threadProps.user.id}
                conversationId={threadProps.conversationId}
                refreshKey={
                  queueAcceptanceKey ?? threadProps.resourceContextResetKey?.toString() ?? null
                }
              >
                {thread}
              </GateReviewScope>
            ) : (
              thread
            )}
          </FailedMessageRetryProvider>
        )
        const scoped = (
          <ChatSteerTargetContext.Provider value={steerTarget}>
            {wrapThread ? (
              wrapThread(content)
            ) : (
              <ScopedSubagentRuntimeProvider
                conversationId={threadProps.conversationId}
                stream={subagentStream}
              >
                {content}
              </ScopedSubagentRuntimeProvider>
            )}
          </ChatSteerTargetContext.Provider>
        )

        return messageQueue ? (
          <ServerMessageQueueProvider controller={messageQueue}>
            {scoped}
          </ServerMessageQueueProvider>
        ) : (
          scoped
        )
      }}
    />
  )
}
