'use client'

import {
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type UIEvent,
} from 'react'
import {
  AuiIf,
  ThreadPrimitive,
  useThreadViewport,
  type AssistantDataUI,
} from '@assistant-ui/react'
import { ArrowDownIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { AiAnswerNotice } from './ai-answer-notice'
import { useOriginalMessage } from './use-original-message'
import { ChatSearchOverlay } from '@/components/chat/chat-search-overlay'
import { Button } from '@/components/ui/button'
import { MissionControlBar } from '@/components/chat/mission-control-bar'
import { DelegatedChildTasks } from '@/components/chat/delegated-child-tasks'
import { SubagentTeamStrip } from '@/components/chat/subagent-team-strip'
import { MemoryRecallChip } from '@/components/chat/memory-recall-chip'
import { ExcludedCapabilitiesBanner } from '@/components/chat/excluded-capabilities-banner'
import { ConversationToolGrantChips } from '@/features/tool-approval/components/conversation-tool-grants'
import { ReconnectIndicator } from '@/components/chat/reconnect-indicator'
import { ThreadScope } from '@/components/chat/approval-navigation'
import { ToolExpansionScope } from './tool-ui/tool-expansion'
import {
  AssistantThreadDynamicContext,
  type AssistantThreadDynamicContextValue,
} from '@/components/chat/assistant-thread-context'
import { ASSISTANT_THREAD_MESSAGE_COMPONENTS } from '@/components/chat/assistant-thread-message-renderers'
import { ThreadComposer } from '@/components/chat/assistant-thread-composer'
import { ComposerColumn } from '@/components/chat/composer-column'
import type { DictationAvailability } from '@/components/chat/use-browser-dictation'
import {
  BuilderComposer,
  BuilderComposerFallback,
} from '@/components/chat/assistant-builder-overrides'
import { isThreadViewportAtBottom } from '@/components/chat/scroll-bottom'
import { cn } from '@/lib/utils'
import type { User } from '@/lib/types/user'
import type { DeepAgentsStateSnapshot } from '@/lib/chat/deepagents-state'
import type { RunActivity } from '@/lib/chat/activity-types'
import type { ChatCommandActions } from '@/lib/chat/commands/chat-command-types'
import type { SkillBrief } from '@/lib/types'
import 'katex/dist/katex.min.css'
import { useSideChat } from '@/components/chat/side-chat/side-chat-context'
import { ThreadToolProgress } from '@/components/chat/assistant-message-loading'
import { CanceledRunSummary } from '@/components/chat/run-summary'
import './markdown-styles.css'

export { GenericToolFallback } from '@/components/chat/tool-ui/generic-tool-ui'
export {
  groupAssistantParts,
  renderGroupedAssistantPart,
} from '@/components/chat/assistant-message-parts'

export interface AssistantThreadProps {
  enableBranchActions?: boolean
  readOnlyConversation?: boolean
  threadHeader?: ReactNode
  loadOlderHistory?: (all?: boolean) => Promise<boolean>
  olderHistoryDisabled?: boolean
  agentImageUrl?: string | null
  agentImagePublicAsset?: boolean
  agentName?: string
  user?: User | null
  modelName?: string
  showTokenBar?: boolean
  showContextGauge?: boolean
  contextWindow?: number | null
  compact?: boolean
  showMessageTimestamp?: boolean
  emptyContent?: ReactNode
  dataUI?: readonly AssistantDataUI[]
  activities?: readonly RunActivity[]
  deepAgentsState?: DeepAgentsStateSnapshot
  enableAttachments?: boolean
  enableComposerResources?: boolean
  enableMessageQueue?: boolean
  enableRunSteer?: boolean
  conversationId?: string
  variant?: 'default' | 'builder' | 'room'
  roomEntryAnchored?: boolean
  roomLatestMessageId?: string
  renderRoomMessage?: (id: string) => ReactNode
  builderModelLabel?: string
  builderAgentSubtitle?: string
  composerHint?: ReactNode
  composer?: ReactNode
  transcriptLabel?: string
  dictationAvailability?: DictationAvailability
  onDictationStart?: () => void
  commandActions?: ChatCommandActions
  linkedSkills?: readonly SkillBrief[]
  retryLastFailedInput?: ChatCommandActions['retryLastFailedInput']
  resourceContextResetKey?: string | number | null
}

export function AssistantThread({
  readOnlyConversation = false,
  enableBranchActions = true,
  threadHeader,
  loadOlderHistory,
  olderHistoryDisabled,
  agentImageUrl,
  agentImagePublicAsset = false,
  agentName,
  user,
  modelName,
  showTokenBar = false,
  showContextGauge = false,
  contextWindow,
  compact = false,
  showMessageTimestamp = false,
  emptyContent,
  dataUI,
  activities = [],
  deepAgentsState,
  enableAttachments = false,
  enableComposerResources = true,
  enableMessageQueue = false,
  enableRunSteer = false,
  conversationId,
  variant = 'default',
  renderRoomMessage,
  roomEntryAnchored,
  roomLatestMessageId,
  builderModelLabel,
  builderAgentSubtitle,
  composerHint,
  composer,
  transcriptLabel,
  dictationAvailability,
  onDictationStart,
  commandActions,
  linkedSkills,
  retryLastFailedInput,
  resourceContextResetKey,
}: AssistantThreadProps) {
  const sideChat = useSideChat()
  const tPage = useTranslations('chat.page')
  const [olderHistoryStatus, setOlderHistoryStatus] = useState<'idle' | 'loading' | 'failed'>(
    'idle',
  )
  const isBuilder = variant === 'builder'
  const isRoom = variant === 'room'
  const [isViewportAtBottom, setIsViewportAtBottom] = useState(true)
  const roomFollowsLatest = useRef(!roomEntryAnchored)
  const handleViewportScroll = useCallback((event: UIEvent<HTMLDivElement>) => {
    const nextIsAtBottom = isThreadViewportAtBottom(event.currentTarget)
    roomFollowsLatest.current = nextIsAtBottom
    setIsViewportAtBottom((current) => (current === nextIsAtBottom ? current : nextIsAtBottom))
  }, [])
  const dynamicContextValue = useMemo<AssistantThreadDynamicContextValue>(
    () => ({
      activities,
      agentImagePublicAsset,
      agentImageUrl,
      agentName,
      builderAgentSubtitle,
      deepAgentsState,
      isBuilder,
      enableBranchActions,
      readOnlyConversation,
      showMessageTimestamp,
      user,
    }),
    [
      activities,
      agentImagePublicAsset,
      agentImageUrl,
      agentName,
      builderAgentSubtitle,
      deepAgentsState,
      isBuilder,
      enableBranchActions,
      readOnlyConversation,
      showMessageTimestamp,
      user,
    ],
  )
  const [searchQuery, setSearchQuery] = useState<string | null>(null)
  const viewportRef = useRef<HTMLDivElement>(null)
  useOriginalMessage(
    viewportRef,
    isRoom || isBuilder || olderHistoryDisabled ? undefined : conversationId,
    loadOlderHistory,
  )
  useLayoutEffect(() => {
    const viewport = viewportRef.current
    if (isRoom && roomLatestMessageId && roomFollowsLatest.current && viewport) {
      viewport.scrollTop = viewport.scrollHeight
    }
  }, [isRoom, roomLatestMessageId])
  const openTranscriptSearch = useCallback(
    async (query: string) => {
      if (!isRoom && loadOlderHistory && !olderHistoryDisabled) {
        setOlderHistoryStatus('loading')
        setOlderHistoryStatus((await loadOlderHistory(true)) ? 'idle' : 'failed')
      }
      setSearchQuery(query)
    },
    [isRoom, loadOlderHistory, olderHistoryDisabled],
  )

  useEffect(() => {
    function handleGlobalKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'f') {
        if (viewportRef.current?.offsetParent == null) return
        event.preventDefault()
        void openTranscriptSearch('')
      }
    }
    window.addEventListener('keydown', handleGlobalKeyDown)
    return () => window.removeEventListener('keydown', handleGlobalKeyDown)
  }, [openTranscriptSearch])

  return (
    <AssistantThreadDynamicContext.Provider value={dynamicContextValue}>
      <ThreadScope conversationId={conversationId ?? null}>
        <ThreadPrimitive.Root
          className="flex h-full min-h-0 flex-col"
          data-chat-selection-thread={sideChat && !isBuilder ? conversationId : undefined}
          data-chat-selection-title={
            sideChat && conversationId === sideChat.mainId ? sideChat.mainTitle : agentName
          }
        >
          {threadHeader}
          {!isRoom && !isBuilder && (
            <>
              {deepAgentsState && deepAgentsState.todos.length > 0 && (
                <MissionControlBar todos={deepAgentsState.todos} live={deepAgentsState.todosLive} />
              )}
              {conversationId ? (
                <DelegatedChildTasks conversationId={conversationId} />
              ) : (
                <SubagentTeamStrip />
              )}
              <MemoryRecallChip />
              <ExcludedCapabilitiesBanner />
              <ConversationToolGrantChips />
            </>
          )}
          <ThreadPrimitive.Viewport
            ref={viewportRef}
            autoScroll={isRoom ? false : undefined}
            scrollToBottomOnRunStart={isRoom ? false : undefined}
            scrollToBottomOnInitialize={isRoom ? false : undefined}
            scrollToBottomOnThreadSwitch={isRoom ? false : undefined}
            data-room-read-viewport={isRoom ? true : undefined}
            tabIndex={isRoom ? 0 : undefined}
            role={transcriptLabel ? 'region' : undefined}
            aria-label={transcriptLabel}
            className="min-h-0 flex-1 overflow-y-auto"
            onScroll={handleViewportScroll}
          >
            {searchQuery !== null ? (
              <ChatSearchOverlay
                initialQuery={searchQuery}
                onClose={() => setSearchQuery(null)}
                searchRootRef={viewportRef}
              />
            ) : null}
            <AuiIf condition={(state) => state.thread.isEmpty}>
              {emptyContent ?? (
                <div className="flex h-full items-center justify-center py-8 text-center text-muted-foreground">
                  <p className="text-sm">{tPage('emptyState')}</p>
                </div>
              )}
            </AuiIf>
            <div
              className={cn(
                'mx-auto w-full px-4 py-4 empty:py-0',
                isBuilder ? 'max-w-4xl space-y-6' : 'max-w-3xl space-y-4',
              )}
            >
              {loadOlderHistory && (
                <div className="flex flex-col items-center gap-2">
                  <Button
                    type="button"
                    data-testid="chat-load-older-messages"
                    size="sm"
                    variant="outline"
                    disabled={olderHistoryDisabled || olderHistoryStatus === 'loading'}
                    onClick={async () => {
                      const viewport = viewportRef.current
                      const anchor =
                        isRoom && viewport
                          ? [
                              ...viewport.querySelectorAll<HTMLElement>(
                                'article[data-moldy-message-id]',
                              ),
                            ].find(
                              (row) =>
                                row.getBoundingClientRect().bottom >
                                viewport.getBoundingClientRect().top,
                            )
                          : undefined
                      const oldOffset = anchor?.getBoundingClientRect().top
                      const currentHeight = viewport?.scrollHeight ?? 0
                      const currentTop = viewport?.scrollTop ?? 0
                      setOlderHistoryStatus('loading')
                      if (await loadOlderHistory()) {
                        setOlderHistoryStatus('idle')
                        requestAnimationFrame(() => {
                          if (!viewport || viewportRef.current !== viewport) return
                          if (anchor?.isConnected && oldOffset !== undefined)
                            viewport.scrollTop += anchor.getBoundingClientRect().top - oldOffset
                          else if (!isRoom)
                            viewport.scrollTop = currentTop + viewport.scrollHeight - currentHeight
                        })
                      } else setOlderHistoryStatus('failed')
                    }}
                  >
                    {tPage(
                      olderHistoryStatus === 'loading' ? 'loadingOlderHistory' : 'loadOlderHistory',
                    )}
                  </Button>
                  {olderHistoryStatus === 'failed' && (
                    <p role="status" className="text-sm text-muted-foreground">
                      {tPage('olderHistoryFailed')}
                    </p>
                  )}
                </div>
              )}
              <ToolExpansionScope key={conversationId}>
                <ThreadPrimitive.Messages>
                  {({ message }) => {
                    if (isRoom) return <>{renderRoomMessage?.(message.id)}</>
                    const Component =
                      message.composer.isEditing && enableBranchActions && !readOnlyConversation
                        ? ASSISTANT_THREAD_MESSAGE_COMPONENTS.UserEditComposer
                        : message.role === 'user'
                          ? ASSISTANT_THREAD_MESSAGE_COMPONENTS.UserMessage
                          : ASSISTANT_THREAD_MESSAGE_COMPONENTS.AssistantMessage
                    return <Component />
                  }}
                </ThreadPrimitive.Messages>
              </ToolExpansionScope>
              {!isRoom && !isBuilder && !readOnlyConversation && (
                <ThreadToolProgress actor={agentName} activities={activities} />
              )}
              {!isRoom && <CanceledRunSummary />}
            </div>
            <AuiIf condition={(state) => !state.thread.isEmpty || !!loadOlderHistory}>
              <ThreadPrimitive.ViewportFooter className="pointer-events-none sticky bottom-0 z-10 flex justify-center pb-2">
                <ScrollToBottomButton isAtBottom={isViewportAtBottom} />
              </ThreadPrimitive.ViewportFooter>
            </AuiIf>
          </ThreadPrimitive.Viewport>
          {dataUI?.map((DataComponent, index) => (
            <DataComponent key={`data-${index}`} />
          ))}
          {!isRoom && <ReconnectIndicator />}
          {readOnlyConversation || (isRoom && !composer)
            ? null
            : (composer ??
              (isBuilder ? (
                <Suspense fallback={<BuilderComposerFallback />}>
                  <BuilderComposer modelLabel={builderModelLabel} />
                </Suspense>
              ) : (
                <ComposerColumn>
                  {composerHint}
                  <ThreadComposer
                    modelName={modelName}
                    showTokenBar={showTokenBar}
                    showContextGauge={showContextGauge}
                    contextWindow={contextWindow}
                    compact={compact}
                    enableAttachments={enableAttachments}
                    enableComposerResources={enableComposerResources}
                    enableMessageQueue={enableMessageQueue}
                    enableRunSteer={enableRunSteer}
                    focusKey={conversationId}
                    dictationAvailability={dictationAvailability}
                    onDictationStart={onDictationStart}
                    commandActions={{
                      ...commandActions,
                      openTranscriptSearch: (argument) => void openTranscriptSearch(argument),
                    }}
                    linkedSkills={linkedSkills}
                    retryLastFailedInput={retryLastFailedInput}
                    resourceContextResetKey={resourceContextResetKey}
                  />
                  <AiAnswerNotice />
                </ComposerColumn>
              )))}
          {(readOnlyConversation || isRoom || isBuilder || composer) && <AiAnswerNotice />}
        </ThreadPrimitive.Root>
      </ThreadScope>
    </AssistantThreadDynamicContext.Provider>
  )
}

function ScrollToBottomButton({ isAtBottom }: { readonly isAtBottom: boolean }) {
  const t = useTranslations('chat.input')
  const scrollToBottom = useThreadViewport((viewport) => viewport.scrollToBottom)
  return (
    <button
      type="button"
      aria-label={t('scrollToBottom')}
      aria-hidden={isAtBottom}
      disabled={isAtBottom}
      tabIndex={isAtBottom ? -1 : 0}
      className={cn(
        'moldy-floating-icon-button flex size-8 items-center justify-center text-muted-foreground',
        isAtBottom ? 'pointer-events-none opacity-0' : 'pointer-events-auto opacity-100',
      )}
      onClick={() => scrollToBottom()}
    >
      <ArrowDownIcon className="size-4" />
    </button>
  )
}
