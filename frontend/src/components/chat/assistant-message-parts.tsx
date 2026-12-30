'use client'

import { AssistantImage } from './assistant-image'
import { AgentSearchResults, HasAgentResults } from './agent-search-results'
import { isAgentPath } from './agent-search-data'
import { DocumentCitation, CitationMessage } from './context/document-citation'
import { remarkDocumentCitations } from './context/remark-document-citations'
import { EvidenceConversation } from './context/document-evidence'
import { MemoryReview } from './tool-ui/memory-review'
import { useTranslations } from 'next-intl'
import { useContext, type ReactNode } from 'react'
import { MessagePrimitive, useAuiState, type EnrichedPartState } from '@assistant-ui/react'
import { StreamdownTextPrimitive } from '@assistant-ui/react-streamdown'
import { AgUiChatActionContext } from '@/lib/ag-ui/chat-action-context'
import { storedChatMessageId } from '@/lib/ag-ui/chat-message-identity'
import { AgUiApprovalBadge } from '@/components/chat/tool-ui/approval-card'
import { restoredToolDecision } from '@/lib/ag-ui/approval-decisions'
import { AgUiToolDataCards } from '@/lib/ag-ui/activity-tool-cards'
import { math } from '@streamdown/math'
import { buildMarkdownComponents } from '@/components/chat/markdown-components'
import { CHAT_STREAMING_REMARK_PLUGINS } from '@/components/chat/markdown-streaming-plugins'
import { toolCallFailed, writeFailure, type WriteFailure } from '@/lib/chat/tool-result-status'
import { GenericToolFallback } from '@/components/chat/tool-ui/generic-tool-ui'
import { ToolMessageScope } from './tool-ui/tool-expansion'
import { ToolGroupContainer } from '@/components/chat/tool-ui/tool-group-container'
import { GroupedApprovalCard } from '@/components/chat/tool-ui/grouped-approval-card'
import { MoldyAgUiBoundTool } from '@/lib/ag-ui/activity-widget'
import {
  groupAssistantParts,
  groupToolName,
  isGroupToolNode,
  type GroupedRenderInfo,
} from '@/lib/chat/group-assistant-parts'

const STREAMDOWN_PLUGINS = { math }
const ANSWER_PLUGINS = [...CHAT_STREAMING_REMARK_PLUGINS, remarkDocumentCitations]
function answerComponents(isStreaming: boolean, agentResults = false) {
  return {
    ...buildMarkdownComponents({
      isStreaming,
      suppressLink: agentResults ? isAgentPath : undefined,
    }),
    img: AssistantImage,
    sup: DocumentCitation,
  }
}
const ANSWER = { streaming: answerComponents(true), final: answerComponents(false) }
const LOOKUP = { streaming: answerComponents(true, true), final: answerComponents(false, true) }

function AssistantTextPart() {
  const isRunning = useAuiState(
    (s) => (s.message?.status as { type?: string } | undefined)?.type === 'running',
  )
  const agUi = useContext(AgUiChatActionContext)
  const conversation = useContext(EvidenceConversation)
  const citationMessage = useAuiState((s) =>
    !s.message || isRunning ? undefined : agUi ? storedChatMessageId(s.message) : s.message.id,
  )
  const hasSavedIdentity = useAuiState((s) =>
    Boolean(
      s.message &&
      (storedChatMessageId(s.message) || s.message.metadata?.custom?.moldySelectedCheckpointId),
    ),
  )
  const markdown = useContext(HasAgentResults) ? LOOKUP : ANSWER
  const components = isRunning ? markdown.streaming : markdown.final
  return (
    <div
      className="prose-chat py-1 text-sm leading-relaxed text-foreground"
      data-chat-quote-text={!isRunning && (!agUi || hasSavedIdentity) ? true : undefined}
      data-chat-streaming={isRunning ? 'true' : undefined}
    >
      <CitationMessage value={citationMessage}>
        <StreamdownTextPrimitive
          plugins={STREAMDOWN_PLUGINS}
          remarkPlugins={conversation ? ANSWER_PLUGINS : CHAT_STREAMING_REMARK_PLUGINS}
          caret={isRunning ? 'block' : undefined}
          components={components as never}
        />
      </CitationMessage>
    </div>
  )
}

function ToolCallFallback({
  toolCallId,
  toolName,
  args,
  result,
  isError,
  failure,
  status,
}: {
  readonly toolCallId: string
  readonly toolName: string
  readonly args: Record<string, unknown>
  readonly result?: unknown
  readonly isError?: boolean
  readonly failure?: WriteFailure
  readonly status: { readonly type: string }
}) {
  return (
    <GenericToolFallback
      toolCallId={toolCallId}
      toolName={toolName}
      args={args}
      result={result}
      isError={isError}
      failure={failure}
      status={status}
    />
  )
}

function OrderedTextPart() {
  return (
    <div className="order-2">
      <AssistantTextPart />
    </div>
  )
}

function OrderedToolCall({
  toolUI,
  toolCallId,
  toolName,
  args,
  result,
  isError,
  failure,
  status,
}: {
  readonly toolUI: ReactNode
  readonly isError: boolean
  readonly failure?: WriteFailure
  readonly toolCallId: string
  readonly toolName: string
  readonly args: Record<string, unknown>
  readonly result?: unknown
  readonly status: { readonly type: string }
}) {
  const t = useTranslations('chat.activity')
  const agUi = useContext(AgUiChatActionContext)
  const decision = useAuiState((state) =>
    state.message?.role === 'assistant'
      ? restoredToolDecision(state.message.metadata.custom, toolCallId)
      : null,
  )
  if (decision === 'reject')
    return (
      <div className="order-1 space-y-1">
        <AgUiApprovalBadge decision={decision} />
        <p className="text-xs text-muted-foreground">{t('notRun')}</p>
      </div>
    )
  const fallback = (
    <ToolCallFallback
      toolCallId={toolCallId}
      toolName={toolName}
      args={args}
      result={result}
      isError={isError}
      failure={failure}
      status={status}
    />
  )
  if (failure === 'not_started') return <div className="order-1">{fallback}</div>
  if (agUi && ['propose_memory', 'save_user_memory', 'save_agent_memory'].includes(toolName)) {
    return <MemoryReview toolCallId={toolCallId} running={status.type === 'running'} />
  }
  return (
    <div className="order-1">
      {decision && <AgUiApprovalBadge decision={decision} />}
      <MoldyAgUiBoundTool toolUI={toolUI}>{fallback}</MoldyAgUiBoundTool>
    </div>
  )
}

export { groupAssistantParts }

export function renderGroupedAssistantPart({ part, children }: GroupedRenderInfo): ReactNode {
  if (isGroupToolNode(part)) {
    const running = part.status?.type === 'running'
    if (part.indices.length < 2) {
      return <div className="order-1">{children}</div>
    }
    if (groupToolName(part) === 'request_approval') {
      return (
        <div className="order-1">
          <GroupedApprovalCard count={part.indices.length}>{children}</GroupedApprovalCard>
        </div>
      )
    }
    return (
      <div className="order-1">
        <ToolGroupContainer
          key={running ? 'running' : 'done'}
          toolName={groupToolName(part)}
          count={part.indices.length}
          running={running}
          indices={part.indices}
        >
          {children}
        </ToolGroupContainer>
      </div>
    )
  }

  switch (part.type) {
    case 'text':
      return <OrderedTextPart />
    case 'tool-call': {
      const leaf = part as Extract<EnrichedPartState, { type: 'tool-call' }>
      return (
        <OrderedToolCall
          toolUI={leaf.toolUI}
          toolCallId={leaf.toolCallId}
          toolName={leaf.toolName}
          args={leaf.args as Record<string, unknown>}
          result={leaf.result}
          isError={toolCallFailed(leaf)}
          failure={writeFailure(leaf.providerMetadata?.agui?.messageMetadata)}
          status={leaf.status}
        />
      )
    }
    case 'data': {
      const leaf = part as Extract<EnrichedPartState, { type: 'data' }>
      return leaf.dataRendererUI
    }
    case 'indicator':
      return null
    default:
      return null
  }
}

export function AssistantMessageParts() {
  return (
    <div className="flex flex-col gap-1.5">
      <ToolMessageScope>
        <AgentSearchResults>
          <MessagePrimitive.GroupedParts groupBy={groupAssistantParts} indicator="never">
            {renderGroupedAssistantPart}
          </MessagePrimitive.GroupedParts>
        </AgentSearchResults>
      </ToolMessageScope>
      <AgUiToolDataCards />
    </div>
  )
}
