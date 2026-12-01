'use client'

import { use, useEffect, useLayoutEffect, useCallback, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useSetAtom } from 'jotai'
import { useTranslations } from 'next-intl'
import type { Conversation } from '@/lib/types'
import { useAgent } from '@/lib/hooks/use-agents'
import { useSession } from '@/lib/auth/session'
import {
  useMarkConversationRead,
  conversationDetailQueryOptions,
  conversationKeys,
  invalidateConversationNavigators,
  upsertConversationNavigatorCache,
} from '@/lib/hooks/use-conversations'
import { useConversationTitle } from '@/lib/hooks/use-conversation-title'
import { useQueryClient } from '@tanstack/react-query'
import { latestTurnUsageAtom, sessionTokenUsageAtom } from '@/lib/stores/chat-store'
import { chatRightRailAtom, toggleArtifactListRailState } from '@/lib/stores/chat-right-rail'
import {
  conversationRuntimeStatusAtom,
  type ConversationRuntimeStatus,
} from '@/lib/stores/chat-navigator-store'
import {
  CHAT_ROUTE_CLEARED_EVENT,
  CHAT_ROUTE_REPLACED_EVENT,
  clearChatRouteReplacement,
  conversationIdFromChatPath,
  isChatRouteReplacedEvent,
  replaceChatRouteWithoutRemount,
} from '@/lib/chat/chat-route-replacement'
import { useLangGraphDraftConversation } from '@/lib/chat/langgraph-runtime/use-langgraph-draft-conversation'
import { MoldyChat } from '@/components/chat/moldy-chat'
import type { ConversationHistoryStatus } from '@/components/chat/moldy-chat-options'
import { ChatEmptyState } from '@/components/chat/chat-empty-state'
import { ConversationGoalCard } from './_components/conversation-goal-card'
import { conversationGoalKeys } from '@/lib/hooks/use-conversation-goal'
import { ChatPageHeader } from '@/components/chat/chat-page-header'
import { ChatWorkCommandConversationContext } from '@/components/chat/conversation-context'
import { useIndependentChatJobs } from '@/lib/hooks/use-independent-chat-jobs'
import { IndependentJobPanel } from '@/components/chat/independent-job-panel'
import { IndependentJobCancelProvider } from '@/components/chat/independent-job-cancel-provider'
import { PinnedConversationSummary } from '@/components/chat/pinned-conversation-summary'
import { AgentReadinessGate } from '@/components/readiness/agent-readiness-gate'
import { ExportDialog } from '@/components/chat/export-dialog'
import { SideChatWorkspace } from '@/components/chat/side-chat/side-chat-workspace'
import { SideChatPanel, ConversationDetailRail } from '@/components/chat/side-chat/side-chat-panel'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'

interface RouteConversationOverride {
  readonly routeKey: string
  readonly conversationId: string
}

interface DraftTitleDetailSuppression {
  readonly routeKey: string
  readonly conversationId: string
}

export default function ChatPage({
  params,
}: {
  params: Promise<{ agentId: string; conversationId: string }>
}) {
  const { agentId, conversationId } = use(params)
  const router = useRouter()
  const queryClient = useQueryClient()
  const routeKey = `${agentId}:${conversationId}`
  const [routeConversationOverride, setRouteConversationOverride] =
    useState<RouteConversationOverride | null>(null)
  const routeConversationId =
    routeConversationOverride?.routeKey === routeKey
      ? routeConversationOverride.conversationId
      : conversationId
  const isDraftConversation = routeConversationId === 'new'
  const startedConversationIdRef = useRef<string | null>(null)
  const [draftTitleDetailSuppression, setDraftTitleDetailSuppression] =
    useState<DraftTitleDetailSuppression | null>(null)
  const draftTitleDetailSuppressionConversationId =
    draftTitleDetailSuppression?.routeKey === routeKey
      ? draftTitleDetailSuppression.conversationId
      : null
  const [suppressEmptyStateForConversationId, setSuppressEmptyStateForConversationId] = useState<
    string | null
  >(null)
  const [exportOpen, setExportOpen] = useState(false)
  const { data: agent } = useAgent(agentId)
  const { data: user } = useSession()
  const [historyStatus, setHistoryStatus] = useState<ConversationHistoryStatus>()
  const history = historyStatus?.conversationId === routeConversationId ? historyStatus : undefined
  const messagesLoading = history?.loading ?? !isDraftConversation
  const historyFailed = history?.failed
  const markConversationRead = useMarkConversationRead(agentId)
  const { mutate: markRead, isPending: isMarkingRead } = markConversationRead
  const t = useTranslations('chat.page')
  const setSessionTokenUsage = useSetAtom(sessionTokenUsageAtom)
  const setLatestTurnUsage = useSetAtom(latestTurnUsageAtom)
  const setRightRail = useSetAtom(chatRightRailAtom)
  const setConversationRuntimeStatus = useSetAtom(conversationRuntimeStatusAtom)

  // 캐시에서 현재 대화 제목만 추출 (전체 목록 구독 방지)
  const currentConversation = queryClient
    .getQueryData<Conversation[]>(conversationKeys.list(agentId))
    ?.find((c) => c.id === routeConversationId)
  const markedReadKeyRef = useRef<string | null>(null)

  useEffect(() => {
    const handleRouteReplacement = (event: Event) => {
      if (!isChatRouteReplacedEvent(event)) return
      const replacedConversationId = conversationIdFromChatPath(event.detail.pathname, agentId)
      if (!replacedConversationId) return
      setRouteConversationOverride({
        routeKey,
        conversationId: replacedConversationId,
      })
    }
    const clearRouteOverride = () => setRouteConversationOverride(null)

    window.addEventListener(CHAT_ROUTE_REPLACED_EVENT, handleRouteReplacement)
    window.addEventListener(CHAT_ROUTE_CLEARED_EVENT, clearRouteOverride)
    window.addEventListener('popstate', clearRouteOverride)
    return () => {
      window.removeEventListener(CHAT_ROUTE_REPLACED_EVENT, handleRouteReplacement)
      window.removeEventListener(CHAT_ROUTE_CLEARED_EVENT, clearRouteOverride)
      window.removeEventListener('popstate', clearRouteOverride)
    }
  }, [agentId, routeKey])

  useEffect(() => {
    markedReadKeyRef.current = null
    startedConversationIdRef.current = null
  }, [agentId, conversationId])

  // M4 — read 처리 effect.
  // ``currentConversation``은 (전체 목록 구독을 피하려고) 캐시에서 동기적으로
  // 읽으므로 이 컴포넌트는 list 쿼리를 구독하지 않는다. 따라서 이 effect가
  // 새 unread를 보고 다시 도는 트리거는 다음 둘뿐이다:
  //   1) ``routeConversationId`` 변경(대화 전환),
  //   2) navigator 무효화로 list 쿼리가 refetch되어 ``unread_count``가 바뀌면서
  //      리렌더가 발생 → 이 effect의 ``currentConversation?.unread_count`` 의존성이
  //      갱신될 때.
  // markedReadKey가 ``${id}:${unreadCount}``라서 같은 unread 값에 대한 중복
  // mark는 한 번으로 억제되고, unread가 늘면 다시 한 번만 mark된다.
  useEffect(() => {
    if (isDraftConversation) return
    if (messagesLoading || isMarkingRead) return
    const unreadCount = currentConversation?.unread_count ?? 0
    if (unreadCount <= 0) return
    const markReadKey = `${routeConversationId}:${unreadCount}`
    if (markedReadKeyRef.current === markReadKey) return
    markedReadKeyRef.current = markReadKey
    markRead(routeConversationId)
  }, [
    currentConversation?.unread_count,
    isDraftConversation,
    isMarkingRead,
    markRead,
    messagesLoading,
    routeConversationId,
  ])

  const setRuntimeStatus = useCallback(
    (id: string, status: ConversationRuntimeStatus) => {
      setConversationRuntimeStatus((current) => ({ ...current, [id]: status }))
    },
    [setConversationRuntimeStatus],
  )
  const handleLangGraphDraftConversationId = useCallback(
    (id: string) => {
      startedConversationIdRef.current = id
      setDraftTitleDetailSuppression({ routeKey, conversationId: id })
    },
    [routeKey],
  )
  const {
    conversationId: langGraphDraftConversationId,
    isBootstrapping: isLangGraphDraftBootstrapping,
    retry: retryDraft,
    retainDraftConversation,
    commitDraftConversation,
  } = useLangGraphDraftConversation({
    agentId,
    isDraftConversation,
    onConversationId: handleLangGraphDraftConversationId,
  })
  const activeConversationId =
    (isDraftConversation ? langGraphDraftConversationId : routeConversationId) || null
  const resolvedSideEffectConversationId = activeConversationId ?? routeConversationId
  // Clear the previous chat before the AG-UI child restores its cached usage in a passive effect.
  // The persisted draft keeps the same ID when its URL is promoted.
  useLayoutEffect(() => {
    setSessionTokenUsage({ inputTokens: 0, outputTokens: 0, cost: 0 })
    setLatestTurnUsage(null)
  }, [agentId, resolvedSideEffectConversationId, setLatestTurnUsage, setSessionTokenUsage])
  // A newly created draft has no runs. Existing conversations get their run scope from history.
  const independentJobs = useIndependentChatJobs(
    isDraftConversation || history?.ready ? activeConversationId : null,
    history?.runId ?? null,
  )
  const jobList =
    activeConversationId &&
    independentJobs.query.isSuccess &&
    !independentJobs.query.isPlaceholderData
      ? independentJobs.query.data
      : null
  const isIndependentJob =
    activeConversationId !== null &&
    (history?.source === 'independent_job' ||
      jobList?.parent_job?.child_conversation_id === activeConversationId)
  const sourceUnavailable = !isDraftConversation && (historyFailed || !history?.source)
  const readOnlyConversation = isIndependentJob || sourceUnavailable
  const titleConversationId = routeConversationId
  const resolvedConversationTitle = useConversationTitle(
    agentId,
    titleConversationId,
    agent?.name,
    {
      detailEnabled:
        draftTitleDetailSuppressionConversationId !== titleConversationId &&
        suppressEmptyStateForConversationId !== titleConversationId,
    },
  )
  const currentTitle = isDraftConversation ? t('newConversation') : resolvedConversationTitle

  const promoteDraftRoute = useCallback(
    (createdConversationId: string) => {
      setRouteConversationOverride({
        routeKey,
        conversationId: createdConversationId,
      })
      replaceChatRouteWithoutRemount(`/agents/${agentId}/conversations/${createdConversationId}`)
    },
    [agentId, routeKey],
  )

  const syncPromotedDraftNavigator = useCallback(
    (createdConversationId: string) => {
      void queryClient
        .fetchQuery({
          ...conversationDetailQueryOptions(createdConversationId),
        })
        .then((conversation) => {
          // M5 — optimistic upsert로 navigator(list/agent pages/global pages)를
          // 즉시 채운다. 여기서 broad invalidate를 또 호출하면 방금 upsert한
          // 페이지/summary가 곧장 stale 처리되어 refetch storm이 나고 optimistic
          // upsert가 무효화된다. navigator 최종 정합은 ``onStreamEnd``가 책임지므로
          // 여기서는 추가 무효화를 하지 않는다.
          upsertConversationNavigatorCache(
            queryClient,
            conversation,
            agent
              ? {
                  id: agent.id,
                  name: agent.name,
                  image_url: agent.image_url ?? null,
                }
              : null,
          )
        })
        .catch(() => {
          // detail fetch 실패로 upsert를 못 했으니, 이때만 navigator를 무효화해
          // 다음 fetch로 새 대화가 목록에 들어오게 한다.
          invalidateConversationNavigators(queryClient, agentId, createdConversationId)
        })
    },
    [agent, agentId, queryClient],
  )

  const onStreamEnd = useCallback(() => {
    // draft에서 시작된 스트림은 ref에 기록된 실제 대화 id로 detail까지 무효화한다
    const settledConversationId = isDraftConversation
      ? startedConversationIdRef.current
      : routeConversationId
    invalidateConversationNavigators(queryClient, agentId, settledConversationId)
    if (settledConversationId) {
      void queryClient.invalidateQueries({
        queryKey: conversationGoalKeys.detail(settledConversationId),
      })
      queryClient.invalidateQueries({
        queryKey: conversationKeys.debugTraces(settledConversationId),
      })
    }
    if (!isDraftConversation) {
      return
    }
    const createdConversationId = startedConversationIdRef.current
    if (createdConversationId) {
      setSuppressEmptyStateForConversationId(createdConversationId)
    }
  }, [agentId, isDraftConversation, queryClient, routeConversationId])

  const hasPersistedRuntime = activeConversationId !== null

  function handleNewConversation() {
    clearChatRouteReplacement()
    router.push(`/agents/${agentId}/conversations/new`)
  }
  const handleOpenTrace = useCallback(() => {
    router.push(`/agents/${agentId}/conversations/${resolvedSideEffectConversationId}/traces`)
  }, [agentId, resolvedSideEffectConversationId, router])
  const handleOpenSettings = useCallback(() => {
    router.push(`/agents/${agentId}/settings`)
  }, [agentId, router])
  const handleToggleArtifacts = useCallback(() => {
    setRightRail((current) =>
      toggleArtifactListRailState(current, resolvedSideEffectConversationId),
    )
  }, [resolvedSideEffectConversationId, setRightRail])
  const handleRuntimeStatusChange = useCallback(
    (status: ConversationRuntimeStatus) => {
      if (activeConversationId) setRuntimeStatus(activeConversationId, status)
    },
    [activeConversationId, setRuntimeStatus],
  )
  const handleBeforeNewMessage = useCallback(() => {
    if (!isDraftConversation) return
    const draftConversationId =
      retainDraftConversation() ?? langGraphDraftConversationId ?? startedConversationIdRef.current
    if (!draftConversationId) return
    startedConversationIdRef.current = draftConversationId
    setSuppressEmptyStateForConversationId(draftConversationId)
  }, [isDraftConversation, langGraphDraftConversationId, retainDraftConversation])
  const handleGoalCreated = useCallback(
    (createdConversationId: string) => {
      if (!isDraftConversation || commitDraftConversation() !== createdConversationId) return
      promoteDraftRoute(createdConversationId)
      syncPromotedDraftNavigator(createdConversationId)
    },
    [commitDraftConversation, isDraftConversation, promoteDraftRoute, syncPromotedDraftNavigator],
  )
  const handleNewMessageAccepted = useCallback(() => {
    const acceptedConversationId =
      commitDraftConversation() ?? startedConversationIdRef.current ?? langGraphDraftConversationId
    if (!acceptedConversationId) return
    startedConversationIdRef.current = acceptedConversationId
    setSuppressEmptyStateForConversationId(acceptedConversationId)
    promoteDraftRoute(acceptedConversationId)
    syncPromotedDraftNavigator(acceptedConversationId)
  }, [
    commitDraftConversation,
    langGraphDraftConversationId,
    promoteDraftRoute,
    syncPromotedDraftNavigator,
  ])

  const emptyContent = <ChatEmptyState agent={agent} fallback={t('emptyState')} />
  const shouldSuppressEmptyContent =
    hasPersistedRuntime &&
    ((activeConversationId !== null &&
      suppressEmptyStateForConversationId === activeConversationId) ||
      (!isDraftConversation && !history?.ready) ||
      (history?.messageCount ?? 0) > 0)
  const renderedEmptyContent = shouldSuppressEmptyContent ? (
    <div aria-hidden="true" />
  ) : (
    emptyContent
  )

  return (
    <SideChatWorkspace
      disabled={readOnlyConversation}
      key={activeConversationId ?? 'draft'}
      conversationId={hasPersistedRuntime ? activeConversationId : null}
      title={currentTitle ?? agent?.name ?? ''}
    >
      <div className="moldy-app-surface flex min-h-0 flex-1 gap-3 overflow-hidden p-3">
        {/* 메인 채팅 카드 */}
        <IndependentJobCancelProvider
          conversationId={activeConversationId}
          jobs={jobList?.jobs ?? []}
        >
          <section className="moldy-panel flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
            <ChatPageHeader
              agent={agent}
              agentId={agentId}
              title={currentTitle}
              onNewConversation={handleNewConversation}
              onOpenSettings={handleOpenSettings}
              onOpenTrace={handleOpenTrace}
              onToggleArtifacts={handleToggleArtifacts}
            />
            {activeConversationId && jobList ? (
              <IndependentJobPanel
                conversationId={activeConversationId}
                runId={readOnlyConversation ? null : independentJobs.runId}
                list={jobList}
                onJob={independentJobs.applyJob}
              />
            ) : null}
            {activeConversationId && !readOnlyConversation ? (
              <ConversationGoalCard
                key={activeConversationId}
                conversationId={activeConversationId}
                onCreating={isDraftConversation ? retainDraftConversation : undefined}
                onCreated={handleGoalCreated}
              />
            ) : null}
            {sourceUnavailable && !messagesLoading && (historyFailed || history?.ready) ? (
              <div role="alert" className="flex items-center gap-2 border-b px-4 py-2 text-sm">
                <span>{t('sourceUnavailable')}</span>
                <Button size="sm" variant="outline" onClick={() => void history?.retry()}>
                  {t('retrySource')}
                </Button>
              </div>
            ) : null}
            <PinnedConversationSummary conversationId={activeConversationId} />
            <AgentReadinessGate
              agentId={agentId}
              agentName={agent?.name}
              conversationId={activeConversationId}
            />

            {/* Thread */}
            {isLangGraphDraftBootstrapping ? (
              <div className="flex-1 px-4 py-4">
                <div className="mx-auto max-w-3xl space-y-4">
                  {Array.from({ length: 3 }).map((_, i) => (
                    <div key={i} className="flex gap-3">
                      <Skeleton className="size-8 rounded-full" />
                      <Skeleton className="moldy-skeleton-message h-16 flex-1" />
                    </div>
                  ))}
                </div>
              </div>
            ) : !activeConversationId ? (
              <div role="alert" className="flex items-center gap-2 px-4 py-2 text-sm">
                <span>{t('draftStartFailed')}</span>
                <Button size="sm" variant="outline" onClick={retryDraft}>
                  {t('retryDraft')}
                </Button>
              </div>
            ) : (
              <MoldyChat
                preset="conversation"
                conversationId={activeConversationId}
                draft={isDraftConversation}
                readOnly={readOnlyConversation}
                agentId={agentId}
                agent={agent}
                emptyContent={renderedEmptyContent}
                onBeforeNewMessage={handleBeforeNewMessage}
                onNewMessageAccepted={handleNewMessageAccepted}
                onHistoryChange={setHistoryStatus}
                onRuntimeStatusChange={handleRuntimeStatusChange}
                onStreamEnd={onStreamEnd}
                user={user}
                commandActions={{
                  createNewConversation: handleNewConversation,
                  openFilesRail: handleToggleArtifacts,
                  ...(activeConversationId ? { openExportChooser: () => setExportOpen(true) } : {}),
                }}
              />
            )}
          </section>
        </IndependentJobCancelProvider>

        {/* 우측 RightRail — sub-agent / tool-result / outline 패널 슬롯 */}
        <ChatWorkCommandConversationContext.Provider
          value={readOnlyConversation ? null : activeConversationId}
        >
          <ConversationDetailRail conversationId={activeConversationId} />
        </ChatWorkCommandConversationContext.Provider>
        <SideChatPanel agentId={agentId} agent={agent} user={user} />
        {activeConversationId ? (
          <ExportDialog
            open={exportOpen}
            onOpenChange={setExportOpen}
            conversationId={activeConversationId}
          />
        ) : null}
      </div>
    </SideChatWorkspace>
  )
}
