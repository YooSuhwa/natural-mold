'use client'

import { DocumentRetries } from '../context/document-retry'
import { useDocumentStatus } from '@/lib/hooks/use-document-status'
import { useCallback, useEffect, useMemo } from 'react'
import { useTranslations } from 'next-intl'
import { useChatHistoryDisplay } from '@/lib/ag-ui/use-chat-history-display'
import { EvidenceConversation, EvidenceLinks } from '../context/document-evidence'
import { useSession } from '@/lib/auth/session'
import { useDocumentUploads } from '@/lib/chat/use-document-uploads'
import { useLangGraphDraftConversation } from '@/lib/chat/langgraph-runtime/use-langgraph-draft-conversation'
import { useAgent } from '@/lib/hooks/use-agents'
import { useConversationDetail, useMessagesEnvelope } from '@/lib/hooks/use-conversations'
import { useSkillBuilderSession } from '@/lib/hooks/use-skill-builder'
import type { Message } from '@/lib/types'
import type { SkillBuilderSession } from '@/lib/types/skill-builder'
import { Button } from '@/components/ui/button'
import { AgentSettingsTarget, DraftConversationId } from '../conversation-context'
import { ToolIconProvider } from '../tool-ui/tool-icon-context'
import { SkillBuilderTryHint } from './skill-builder-try-hint'
import { ChatRuntimeSection } from '../chat-runtime-section'
import type { ConversationOptions, MoldyChatProps } from '../moldy-chat-options'
import { SkillBuilderAutoRequest, resolveAutoFirstMessage } from './skill-builder-auto-request'
import { useConversationFeedback } from './use-conversation-feedback'

const emptyMessages: Message[] = []
const idle = () => undefined

type BoundOptions = ConversationOptions & {
  conversationId: string
  preset: 'conversation' | 'quote' | 'skillBuilder'
  draft?: boolean
  skillSession?: SkillBuilderSession
  agentName?: string
}

function BoundChat(props: BoundOptions & { agentId: string }) {
  const { agent, agentId, conversationId, draft, onHistoryChange, onStreamEnd, preset } = props
  const { data: user } = useSession()
  const { display, onHistoryDisplay, updateDisplay } = useChatHistoryDisplay(conversationId)
  const fallback = !draft && display === null
  const legacy = useMessagesEnvelope(conversationId, fallback)
  const run = legacy.data?.active_run ?? legacy.data?.latest_run
  const envelope =
    display ??
    (fallback && !legacy.isPlaceholderData && (!run || run.conversation_id === conversationId)
      ? legacy.data
      : undefined)
  const messages = envelope?.messages ?? emptyMessages
  const feedback = useConversationFeedback(conversationId, messages, updateDisplay)
  const source = envelope?.conversation_source
  const runId = envelope?.active_run?.id ?? envelope?.latest_run?.id
  const ready = Boolean(envelope)
  const failed = fallback && legacy.isError
  const loading = fallback && legacy.isLoading
  const { refetch } = legacy
  const retry = useCallback(() => {
    if (display && !source) onHistoryDisplay(conversationId, null)
    else void refetch()
  }, [conversationId, display, onHistoryDisplay, refetch, source])
  useEffect(() => {
    onHistoryChange?.({
      conversationId,
      source,
      runId,
      messageCount: messages.length,
      ready,
      loading,
      failed,
      retry,
    })
  }, [
    conversationId,
    source,
    runId,
    messages.length,
    ready,
    loading,
    failed,
    retry,
    onHistoryChange,
  ])
  const handleEnd = useCallback(
    (mutated: boolean) => {
      if (fallback) void refetch()
      onStreamEnd?.(mutated)
    },
    [fallback, refetch, onStreamEnd],
  )
  const conversation = preset === 'conversation'
  const readOnly = Boolean(
    props.readOnly ||
    source === 'independent_job' ||
    (conversation && !draft && (failed || !source)),
  )
  const attachments = preset !== 'quote' && (props.features?.attachments ?? true)
  const uploadAdapter = useDocumentUploads(attachments && conversation && !readOnly)
  const tDocuments = useTranslations('chat.documentJobs')
  const { jobs, evidence } = useDocumentStatus(
    conversationId,
    runId,
    !!envelope?.active_run,
    conversation && !readOnly,
  )
  const steer = props.features?.steer ?? preset !== 'skillBuilder'
  const tBuilder = useTranslations('skill.builderChat')
  const firstRequest = resolveAutoFirstMessage(props.skillSession, failed ? undefined : envelope)
  const successful = new Set<string>()
  const visibleJobs = jobs.data?.items.filter((job) => {
    if (job.status !== 'ready' || !job.filename || job.missing_pages?.length || job.retry_reference)
      return true
    if (successful.has(job.filename)) return false
    successful.add(job.filename)
    return true
  })
  const composerHint = props.skillSession ? (
    <>
      <SkillBuilderAutoRequest key={conversationId} text={firstRequest} />
      <SkillBuilderTryHint />
    </>
  ) : visibleJobs?.length || evidence.data?.items.length ? (
    <div role="status" className="text-xs text-muted-foreground">
      <EvidenceLinks evidence={evidence} />
      {visibleJobs?.map((job, index) => (
        <span className="mr-2" key={job.job_id ?? index}>
          {job.filename ? job.filename + ' · ' : null}
          {tDocuments(job.status)}
          {job.missing_pages?.length
            ? tDocuments('missingPages', { pages: job.missing_pages.join(', ') })
            : null}
        </span>
      ))}
    </div>
  ) : undefined
  return (
    <EvidenceConversation
      value={conversation && !readOnly && source === 'ui' ? conversationId : null}
    >
      <DocumentRetries
        value={
          conversation && !readOnly && !envelope?.active_run
            ? (jobs.data?.items.flatMap((job) =>
                job.retry_reference ? [job.retry_reference] : [],
              ) ?? [])
            : []
        }
      >
        <AgentSettingsTarget
          value={
            conversation &&
            !readOnly &&
            agent?.id === agentId &&
            agent.my_permissions?.includes('can_view_config')
              ? `/agents/${encodeURIComponent(agentId)}/settings`
              : null
          }
        >
          <ChatRuntimeSection
            chatPreset={preset}
            activeConversationId={conversationId}
            agentId={agentId}
            activeRun={envelope?.active_run ?? null}
            latestRun={envelope?.latest_run ?? null}
            agentImageUrl={agent?.image_url}
            agentName={props.agentName ?? agent?.name}
            attachmentAdapter={attachments && !readOnly ? uploadAdapter : undefined}
            feedbackAdapter={conversation && !readOnly ? feedback : undefined}
            enableRunSteer={steer && !readOnly}
            enableMessageQueue={props.features?.queue}
            compact={preset === 'quote'}
            readOnlyConversation={readOnly}
            showContextGauge={conversation}
            contextWindow={agent?.model?.context_window}
            modelName={agent?.model?.display_name}
            linkedSkills={agent?.skills}
            messages={messages}
            user={props.user ?? user}
            threadHeader={props.threadHeader}
            emptyContent={
              props.skillSession && failed ? (
                <div role="alert">
                  {tBuilder('sessionUnavailableTitle')}
                  <Button onClick={retry}>{tBuilder('retryHistory')}</Button>
                </div>
              ) : firstRequest ? (
                <p
                  role="status"
                  aria-live="polite"
                  className="py-6 text-center text-sm text-muted-foreground"
                >
                  {tBuilder('sending')}
                </p>
              ) : (
                props.emptyContent
              )
            }
            composerHint={composerHint}
            commandActions={props.commandActions}
            onHistoryDisplay={onHistoryDisplay}
            onStreamEnd={handleEnd}
            onBeforeNewMessage={props.onBeforeNewMessage}
            onNewMessageAccepted={props.onNewMessageAccepted}
            onRuntimeStatusChange={props.onRuntimeStatusChange ?? idle}
          />
        </AgentSettingsTarget>
      </DocumentRetries>
    </EvidenceConversation>
  )
}

function ChatWithAgent(props: BoundOptions & { agentId: string }) {
  const agentQuery = useAgent(props.agentId)
  const agent = props.agent ?? agentQuery.data
  const toolIconIds = useMemo<Record<string, string>>(() => {
    const map: Record<string, string> = {}
    for (const tool of agent?.tools ?? []) {
      if (tool.icon_id) map[tool.name] = tool.icon_id
    }
    return map
  }, [agent?.tools])

  const mcpServerNames = useMemo<Record<string, string>>(() => {
    const map: Record<string, string> = {}
    for (const mcpTool of agent?.mcp_tools ?? []) {
      map[mcpTool.name] = mcpTool.server_name ?? 'MCP'
    }
    return map
  }, [agent?.mcp_tools])

  return (
    <ToolIconProvider iconIds={toolIconIds} mcpServers={mcpServerNames}>
      <DraftConversationId value={props.draft ? props.conversationId : null}>
        <BoundChat {...props} agent={agent} />
      </DraftConversationId>
    </ToolIconProvider>
  )
}

function ChatById(props: BoundOptions) {
  const detail = useConversationDetail(props.conversationId)
  const t = useTranslations('chat.page')
  if (!detail.data || detail.isPlaceholderData)
    return detail.isError ? (
      <Button onClick={() => void detail.refetch()}>{t('retrySource')}</Button>
    ) : null
  return <ChatWithAgent {...props} agentId={detail.data.agent_id} />
}

export function ConversationChat(props: BoundOptions) {
  const agentId = props.agentId ?? props.agent?.id
  if (!agentId) return <ChatById {...props} />
  return <ChatWithAgent {...props} agentId={agentId} />
}

export function NewConversationChat(props: ConversationOptions & { agentId: string }) {
  const t = useTranslations('chat.page')
  const draft = useLangGraphDraftConversation({
    agentId: props.agentId,
    isDraftConversation: true,
    onConversationId: idle,
  })
  if (!draft.conversationId)
    return draft.error ? <Button onClick={draft.retry}>{t('retryDraft')}</Button> : null
  return (
    <ConversationChat
      {...props}
      preset="conversation"
      draft
      conversationId={draft.conversationId}
      onBeforeNewMessage={() => {
        draft.retainDraftConversation()
        props.onBeforeNewMessage?.()
      }}
      onNewMessageAccepted={() => {
        draft.commitDraftConversation()
        props.onNewMessageAccepted?.()
      }}
    />
  )
}

export function SkillBuilderChat(props: Extract<MoldyChatProps, { preset: 'skillBuilder' }>) {
  const session = useSkillBuilderSession(props.sessionId)
  const t = useTranslations('skill.builderChat')
  if (!session.data?.agent_id || !session.data.conversation_id)
    return session.isError ? <p role="alert">{t('sessionUnavailableTitle')}</p> : null
  return (
    <BoundChat
      {...props}
      agentName={t('title')}
      agentId={session.data.agent_id}
      conversationId={session.data.conversation_id}
      skillSession={session.data}
    />
  )
}
