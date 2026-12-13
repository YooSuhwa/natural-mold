'use client'

import { BuilderTimeline } from '../tool-ui/phase-timeline-ui'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useDraftChatRuntime } from './use-draft-chat-runtime'
import { Provider as JotaiProvider } from 'jotai'
import { useQueryClient } from '@tanstack/react-query'
import { SparklesIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { AgUiRuntimeSection } from '@/components/chat/ag-ui-runtime-section'
import { MoldyChatView } from '../moldy-chat-view'
import { MoldyInitialChatTurn } from '@/components/chat/moldy-initial-chat-turn'
import { Button } from '@/components/ui/button'
import { useChatHistoryDisplay } from '@/lib/ag-ui/use-chat-history-display'
import { getBuilderDraft, putBuilderDraft } from '@/lib/agents/private-chat-session-storage'
import { useSession } from '@/lib/auth/session'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import {
  useBuilderStatus,
  useBuilderChatBinding,
  useStartBuilderChat,
} from '@/lib/hooks/use-private-chat'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import type { BuilderConversation, Message } from '@/lib/types'
import type { BuilderChatOptions } from '../moldy-chat-options'

const EMPTY_MESSAGES: Message[] = []
const noop = () => undefined
interface DraftSubmission {
  readonly id: string
  readonly text: string
  readonly savedKey: string
}

export function AgentBuilderChat(params: BuilderChatOptions) {
  const { activeOrganization } = useActiveOrganization()
  const { data: user } = useSession()
  const t = useTranslations('agent.conversational')
  const { generation } = currentOrgScope()
  if (!activeOrganization || !user)
    return (
      <p role="status" className="p-4 text-sm text-muted-foreground">
        {t('loadingSession')}
      </p>
    )
  return (
    <BuilderSessionPage
      key={`${generation}:${activeOrganization.id}:${user.id}`}
      ownerKey={`${activeOrganization.id}:${user.id}`}
      params={params}
    />
  )
}

function BuilderSessionPage({
  params,
  ownerKey,
}: {
  readonly params: BuilderChatOptions
  readonly ownerKey: string
}) {
  const t = useTranslations('agent.conversational')
  const common = useTranslations('common')
  const { onCompleted, onRequest, onSessionCreated } = params
  const [created, setCreated] = useState<BuilderConversation>()
  const draft = useRef<DraftSubmission | null>(null)
  const autoRequested = useRef<string | null>(null)
  const sessionId = params.sessionId ?? created?.id
  const bound = useBuilderChatBinding(ownerKey, sessionId, created?.id)
  const session = created?.id === sessionId ? created : bound.data
  const {
    data: status,
    refetch: refreshStatus,
    isError: statusFailed,
  } = useBuilderStatus(ownerKey, session?.id)
  const latest = status?.status === 'completed' ? status : session
  const completedId = latest?.status === 'completed' ? latest.agent_id : null
  const roomSessionId = latest?.has_room_return ? latest.id : undefined
  const qc = useQueryClient()
  const onStreamEnd = useCallback(() => {
    void refreshStatus()
  }, [refreshStatus])
  useEffect(() => {
    if (!completedId) return
    void qc.invalidateQueries({ queryKey: agentQueryKeys.all })
    if (roomSessionId) onCompleted?.(completedId, roomSessionId)
    else onCompleted?.(completedId)
  }, [completedId, qc, onCompleted, roomSessionId])

  const { mutateAsync: open, isError: openFailed } = useStartBuilderChat()

  const submit = useCallback(
    async (content: string, signal?: AbortSignal) => {
      const text = content.trim()
      if (!text) return
      const scope = currentOrgScope()
      const previous = draft.current
      const id =
        previous?.text === text
          ? previous.id
          : (!previous && params.requestId) || crypto.randomUUID()
      const input = { id, text, savedKey: `moldy:builder:${ownerKey}:${id}` }
      draft.current = input
      autoRequested.current = id
      putBuilderDraft(input.savedKey, text)
      onRequest?.(id)
      const result = await open({ id, text, signal })
      signal?.throwIfAborted()
      if (!isOrgScopeCurrent(scope)) return
      setCreated(result)
      putBuilderDraft(input.savedKey, null)
      onSessionCreated?.(result.id)
    },
    [onRequest, onSessionCreated, open, ownerKey, params.requestId],
  )

  useEffect(() => {
    if (sessionId) return
    const id = params.requestId ?? params.initialMessage
    if (!id || autoRequested.current === id) return
    const text =
      params.initialMessage ??
      (params.requestId ? getBuilderDraft(`moldy:builder:${ownerKey}:${params.requestId}`) : null)
    if (!text) return
    autoRequested.current = id
    void submit(text).catch(noop)
  }, [ownerKey, params.initialMessage, params.requestId, sessionId, submit])

  return (
    <>
      {(openFailed || bound.isError || statusFailed) && (
        <div role="alert" className="flex items-center gap-3 p-4 text-sm">
          {t('sessionUnavailable')}
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              if (statusFailed) void refreshStatus()
              else if (sessionId) void bound.refetch()
              else if (draft.current) void submit(draft.current.text).catch(noop)
            }}
          >
            {common('retry')}
          </Button>
        </div>
      )}
      {session && (!completedId || !onCompleted) ? (
        <JotaiProvider key={session.conversation_id}>
          <BoundBuilderChat
            session={session}
            phase={status?.current_phase ?? session.current_phase}
            completed={Boolean(completedId)}
            onStreamEnd={onStreamEnd}
          />
        </JotaiProvider>
      ) : sessionId ? (
        !bound.isError && (
          <p role="status" className="p-4 text-sm text-muted-foreground">
            {t('loadingSession')}
          </p>
        )
      ) : (
        <BuilderDraftChat submit={submit} />
      )}
    </>
  )
}

function BuilderDraftChat({
  submit,
}: {
  readonly submit: (text: string, signal: AbortSignal) => Promise<void>
}) {
  const t = useTranslations('agent.conversational')
  const runtime = useDraftChatRuntime(submit)
  return (
    <MoldyChatView
      preset="agentBuilder"
      runtime={runtime}
      threadProps={{
        builderModelLabel: t('builderModelLabel'),
        builderAgentSubtitle: t('builderAgentSubtitle'),
        agentName: t('builderAgentName'),
        emptyContent: <BuilderWelcomeContent />,
      }}
    />
  )
}

function BoundBuilderChat({
  phase,
  session,
  completed,
  onStreamEnd,
}: {
  readonly phase: number
  readonly completed: boolean
  readonly session: BuilderConversation
  readonly onStreamEnd: () => void
}) {
  const t = useTranslations('agent.conversational')
  const { conversation_id: conversationId } = session
  const { display, onHistoryDisplay } = useChatHistoryDisplay(conversationId)
  const initialMessage =
    !completed &&
    display &&
    !display.messages.length &&
    !display.active_run &&
    !display.latest_run &&
    session.status === 'building'
      ? session.user_request
      : undefined
  const threadHeader = initialMessage ? (
    <MoldyInitialChatTurn text={initialMessage} request="initialAgentBuilderRequest" />
  ) : undefined

  return (
    <AgUiRuntimeSection
      agentId={session.conversation_agent_id}
      conversationId={conversationId}
      onHistoryDisplay={onHistoryDisplay}
      onRuntimeStatusChange={noop}
      onStreamEnd={onStreamEnd}
      serverLatestRun={display?.latest_run ?? null}
      serverMessages={display?.messages ?? EMPTY_MESSAGES}
      threadProps={{
        chatPreset: 'agentBuilder',
        readOnlyConversation: completed,
        conversationId,
        agentName: t('builderAgentName'),
        builderModelLabel: t('builderModelLabel'),
        builderAgentSubtitle: t('builderAgentSubtitle'),
        threadHeader: (
          <>
            <BuilderTimeline phase={phase} completed={completed} />
            {threadHeader}
          </>
        ),
        emptyContent: <BuilderWelcomeContent />,
      }}
    />
  )
}

function BuilderWelcomeContent() {
  const t = useTranslations('agent.conversational')
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 px-6 py-12 text-center">
      <div className="moldy-dashboard-action-icon moldy-status-accent flex size-16 items-center justify-center">
        <SparklesIcon className="size-8" />
      </div>
      <div>
        <h2 className="text-xl font-bold">{t('welcomeTitle')}</h2>
        <p className="mt-2 max-w-md text-sm text-muted-foreground">{t('welcomeDescription')}</p>
        <p className="mt-3 text-xs text-muted-foreground">{t('example')}</p>
      </div>
    </div>
  )
}
