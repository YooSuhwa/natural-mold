'use client'

import { useCallback, useContext, useMemo, useRef, useState } from 'react'
import { AuiIf, ComposerPrimitive, useAui, useAuiState } from '@assistant-ui/react'
import { CoinsIcon, FolderOpenIcon, PaperclipIcon, SendIcon, WandSparklesIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { useAtom, useAtomValue, useSetAtom } from 'jotai'
import { Button } from '@/components/ui/button'
import {
  ChatSteerTargetContext,
  useRunSteerSubmission,
} from '@/lib/hooks/use-conversation-run-steers'
import {
  CHAT_RUNNING_ENTER,
  CHAT_STEER,
  useFeatureEnabled,
  useMySettingValue,
} from '@/lib/hooks/use-feature-settings'
import { cn } from '@/lib/utils'
import { ContextWindowGauge } from '@/components/chat/context-window-gauge'
import { ImeSafeComposerInput } from '@/components/chat/ime-safe-composer-input'
import { ComposerGhostSuggestion } from '@/components/chat/composer-ghost-suggestion'
import { useComposerHistory } from '@/components/chat/use-composer-history'
import { useFollowupGhost } from '@/components/chat/use-followup-ghost'
import { useFollowupSuggestion } from '@/components/chat/use-followup-suggestion'
import { useChatConversationId } from '@/components/chat/conversation-context'
import { AgUiChatActionContext } from '@/lib/ag-ui/chat-action-context'
import { useAgUiQueueComposer } from '@/lib/ag-ui/chat-queue-composer'
import { useInvalidateFilesOnRunComplete } from '@/components/chat/use-files-run-sync'
import { formatComposerCost, TokenBar } from '@/components/chat/assistant-composer-usage'
import { AttachmentChip } from '@/components/chat/assistant-composer-attachment'
import { ComposerDictationControl } from '@/components/chat/composer-dictation-control'
import type { DictationAvailability } from '@/components/chat/use-browser-dictation'
import { ApplyNowControl, RunSteerHistory } from '@/components/chat/run-steer-controls'
import { ServerMessageQueuePanel } from '@/components/chat/message-queue/server-message-queue-panel'
import { followupEnabledAtom } from '@/lib/stores/chat-followup'
import {
  chatCancelInFlightAtom,
  latestTurnUsageAtom,
  sessionTokenUsageAtom,
} from '@/lib/stores/chat-store'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { reportClientWarning } from '@/lib/logging/client-logger'
import { ChatComposerTriggers } from '@/components/chat/context/chat-composer-triggers'
import { ResourceContextChips } from '@/components/chat/context/resource-context-chips'
import { QuoteComposerBridge } from '@/components/chat/side-chat/quote-composer-bridge'
import { useSideChat } from '@/components/chat/side-chat/side-chat-context'
import { QuoteContextChips, isMessageQuote } from '@/components/chat/side-chat/quote-context-chips'
import { createChatCommands } from '@/lib/chat/commands/chat-command-catalog'
import { dispatchChatCommand } from '@/lib/chat/commands/chat-command-dispatch'
import type { ChatCommandActions, ChatCommandCopy } from '@/lib/chat/commands/chat-command-types'
import { useResourceContextCandidates } from '@/lib/chat/context/use-resource-context-candidates'
import { useResourceContextComposer } from '@/lib/chat/context/use-resource-context-composer'
import type { ResourceContextKind } from '@/lib/chat/context/resource-context'
import type { SkillBrief } from '@/lib/types'
import { toast } from 'sonner'

export interface ThreadComposerProps {
  readonly modelName?: string
  readonly showTokenBar?: boolean
  readonly showContextGauge?: boolean
  readonly contextWindow?: number | null
  readonly compact?: boolean
  readonly enableAttachments?: boolean
  readonly enableMessageQueue?: boolean
  readonly enableRunSteer?: boolean
  readonly focusKey?: string | null
  readonly dictationAvailability?: DictationAvailability
  readonly onDictationStart?: () => void
  readonly commandActions?: ChatCommandActions
  readonly linkedSkills?: readonly SkillBrief[]
  readonly retryLastFailedInput?: ChatCommandActions['retryLastFailedInput']
  readonly resourceContextResetKey?: string | number | null
}

export function ThreadComposer({
  modelName,
  showTokenBar,
  showContextGauge = false,
  contextWindow,
  compact,
  enableAttachments = false,
  enableMessageQueue = false,
  enableRunSteer = false,
  focusKey,
  dictationAvailability = 'unsupported',
  onDictationStart = () => {},
  commandActions = {},
  linkedSkills = [],
  retryLastFailedInput,
  resourceContextResetKey,
}: ThreadComposerProps) {
  const t = useTranslations('chat.input')
  const tMsg = useTranslations('chat.message')
  const steerAllowed = useFeatureEnabled(CHAT_STEER)
  const tFiles = useTranslations('chat.files')
  const tFollowup = useTranslations('chat.followup')
  const tQueue = useTranslations('chat.queue')
  const tCommands = useTranslations('chat.commands')
  const tContext = useTranslations('chat.resourceContext')
  const conversationId = useChatConversationId()
  const setRightRail = useSetAtom(chatRightRailAtom)
  useInvalidateFilesOnRunComplete(conversationId)
  const composerTextareaRef = useRef<HTMLTextAreaElement | null>(null)
  const [attachmentButton, setAttachmentButton] = useState<HTMLButtonElement | null>(null)
  const aui = useAui()
  const isRunning = useAuiState((state) => state.thread.isRunning)
  const sideChat = useSideChat()
  const resourceContext = useResourceContextComposer(
    resourceContextResetKey,
    conversationId === sideChat?.sideId ? sideChat?.draft.current?.references : undefined,
  )
  const agUi = useContext(AgUiChatActionContext)
  const { sendQueued, isSubmitting } = useAgUiQueueComposer(
    agUi,
    conversationId,
    resourceContext.clear,
  )
  const steerTarget = useContext(ChatSteerTargetContext)
  const approvalRunId = enableRunSteer && steerAllowed ? steerTarget?.approvalRunId : undefined
  const serverQueueSend =
    agUi && (agUi.shouldQueue || isRunning || isSubmitting) ? sendQueued : undefined
  const canStop = agUi?.canStopActiveRun ?? isRunning
  const stop = useCallback(async () => {
    try {
      if (agUi) await agUi.stopActiveRun()
      else aui.thread.cancelRun()
    } catch (error) {
      reportClientWarning('ThreadComposer', 'Could not stop the active run', error)
      toast.error(tQueue('failed'))
    }
  }, [agUi, aui, tQueue])
  const sendToQueue = (steer: boolean) => {
    if (serverQueueSend) void serverQueueSend(steer)
    else aui.composer.send({ steer })
  }
  // "지금 반영": the running work takes the draft when it can; otherwise the user is shown
  // that the work will be stopped and confirms it.
  const runSteer = useRunSteerSubmission(
    conversationId ?? '',
    resourceContext.references,
    enableRunSteer && Boolean(conversationId) && steerAllowed,
    approvalRunId,
    { attachmentAdapter: agUi?.attachmentAdapter, clearReferences: resourceContext.clear },
  )
  const [applyNowOpen, setApplyNowOpen] = useState(false)
  const applyNow = () => {
    // A second press while the first is still on its way must not offer to stop the run.
    if (aui.composer.getState().isEmpty || runSteer.submitting) return
    if (runSteer.ready) runSteer.send()
    else setApplyNowOpen(true)
  }
  const runtimeQueue = useAuiState((s) => s.thread.isRunning && s.thread.capabilities.queue)
  // The choice belongs to the work that was running when it was opened.
  if (applyNowOpen && !approvalRunId && !serverQueueSend && !runtimeQueue) setApplyNowOpen(false)
  const runningEnter = useMySettingValue(CHAT_RUNNING_ENTER) === 'steer' ? 'steer' : 'queue'
  const keySend = approvalRunId
    ? applyNow
    : serverQueueSend || runtimeQueue
      ? (now: boolean) => (now ? applyNow() : sendToQueue(false))
      : undefined
  const resourceCandidates = useResourceContextCandidates({ conversationId, linkedSkills })
  useFollowupSuggestion(conversationId)
  const [followupEnabled, setFollowupEnabled] = useAtom(followupEnabledAtom)
  const { ghostText, handleGhostKeyDown, acceptGhost } = useFollowupGhost(
    conversationId,
    composerTextareaRef,
  )
  const { handleHistoryKeyDown } = useComposerHistory(conversationId)
  const [composing, setComposing] = useState(false)
  const ghostVisible = Boolean(ghostText) && !composing
  const openFilesPanel = useCallback(() => {
    if (!conversationId) return
    setRightRail({ mode: 'artifacts', artifacts: { conversationId, view: 'list' } })
  }, [conversationId, setRightRail])
  const openFilePicker = useCallback(() => attachmentButton?.click(), [attachmentButton])
  const tokenUsage = useAtomValue(sessionTokenUsageAtom)
  const latestTurnUsage = useAtomValue(latestTurnUsageAtom)
  const hasTokens = showTokenBar && (tokenUsage.inputTokens > 0 || tokenUsage.outputTokens > 0)
  const hasCost = showTokenBar && tokenUsage.cost > 0
  const showTopModelName = Boolean(modelName) && !showContextGauge
  const topBarVisible = !showContextGauge && (showTopModelName || hasTokens)
  const categoryLabels = useMemo<Readonly<Record<ResourceContextKind, string>>>(
    () => ({
      file: tContext('file'),
      artifact: tContext('artifact'),
      skill: tContext('skill'),
      conversation: tContext('conversation'),
    }),
    [tContext],
  )
  const commandCopy = useMemo<ChatCommandCopy>(
    () => ({
      search: { label: tCommands('search.label'), description: tCommands('search.description') },
      export: { label: tCommands('export.label'), description: tCommands('export.description') },
      files: { label: tCommands('files.label'), description: tCommands('files.description') },
      attach: { label: tCommands('attach.label'), description: tCommands('attach.description') },
      new: { label: tCommands('new.label'), description: tCommands('new.description') },
      retry: { label: tCommands('retry.label'), description: tCommands('retry.description') },
      compact: { label: tCommands('compact.label'), description: tCommands('compact.description') },
      stop: { label: tCommands('stop.label'), description: tCommands('stop.description') },
      help: { label: tCommands('help.label'), description: tCommands('help.description') },
    }),
    [tCommands],
  )
  const commands = useMemo(() => {
    return createChatCommands(
      {
        ...commandActions,
        openFilesRail: conversationId ? openFilesPanel : undefined,
        openFilePicker: enableAttachments ? openFilePicker : undefined,
        retryLastFailedInput,
        stopRunAndPauseQueue: canStop ? stop : undefined,
        openHelp: (argument) => aui.composer.setText(`/${argument}`),
      },
      commandCopy,
      tCommands('unavailable'),
    )
  }, [
    aui,
    commandActions,
    commandCopy,
    conversationId,
    enableAttachments,
    canStop,
    stop,
    openFilesPanel,
    openFilePicker,
    retryLastFailedInput,
    tCommands,
  ])

  return (
    <ComposerPrimitive.Root
      className="moldy-chat-card relative z-20 overflow-visible @container"
      data-moldy-thread-composer
      onSubmit={
        approvalRunId || serverQueueSend
          ? (event) => {
              event.preventDefault()
              if (approvalRunId) applyNow()
              else void serverQueueSend?.(false)
            }
          : undefined
      }
    >
      {enableMessageQueue ? (
        <ServerMessageQueuePanel
          steerRunId={
            enableRunSteer && steerAllowed ? (approvalRunId ?? steerTarget?.activeRunId) : null
          }
          waitingForApproval={Boolean(approvalRunId)}
          conversationId={conversationId}
          watching={isRunning || Boolean(steerTarget?.approvalRunId)}
          labels={{
            title: tQueue('title'),
            paused: tQueue('paused'),
            resume: tQueue('resume'),
            edit: tQueue('edit'),
            save: tQueue('save'),
            cancelEdit: tQueue('cancelEdit'),
            steerAction: tQueue('steerAction'),
            sendNow: tQueue('sendNow'),
            cancelSteer: tQueue('cancelSteer'),
            moreActions: tQueue('moreActions'),
            remove: tQueue('remove'),
            steer: tQueue('steer'),
            moveUp: tQueue('moveUp'),
            moveDown: tQueue('moveDown'),
            sending: tQueue('sending'),
            queued: tQueue('queued'),
            applied: tQueue('applied'),
            failed: tQueue('failed'),
            restore: tQueue('restore'),
          }}
        />
      ) : null}
      {enableRunSteer && conversationId && (
        <RunSteerHistory key={conversationId} conversationId={conversationId} />
      )}
      {topBarVisible && (
        <div className="flex items-center gap-3 border-b border-border/60 bg-primary/35 px-3.5 py-1.5 text-xs text-muted-foreground">
          {showTopModelName && <span className="font-medium text-foreground/70">{modelName}</span>}
          {hasTokens && (
            <TokenBar tokenUsage={tokenUsage} showDivider={false} className="ml-auto" />
          )}
        </div>
      )}
      {enableAttachments && (
        <ComposerPrimitive.Attachments>{() => <AttachmentChip />}</ComposerPrimitive.Attachments>
      )}
      <div className="relative">
        <ChatComposerTriggers
          commands={commands}
          commandAriaLabel={tCommands('ariaLabel')}
          resourceCandidates={resourceCandidates.candidates}
          selectedResourceCount={resourceContext.references.length}
          resourceCategoryLabels={categoryLabels}
          resourceAriaLabel={tContext('ariaLabel')}
          resourceLimitReason={tContext('limit')}
          onResourceSelect={(reference) => resourceContext.add(reference)}
        >
          <ResourceContextChips
            references={resourceContext.references.filter(
              (reference) => !isMessageQuote(reference),
            )}
            labels={categoryLabels}
            removeLabel={(label) => tContext('remove', { label })}
            onRemove={resourceContext.remove}
          />
          <QuoteComposerBridge
            context={resourceContext}
            inputRef={composerTextareaRef}
            queueSend={serverQueueSend}
          />
          <QuoteContextChips
            references={resourceContext.references}
            onRemove={resourceContext.remove}
            onUpdate={resourceContext.update}
          />
          <div className="relative">
            <ImeSafeComposerInput
              ref={composerTextareaRef}
              autoFocus
              autoFocusKey={focusKey}
              placeholder={ghostVisible ? '' : t('placeholder')}
              submitMode="enter"
              queueSend={keySend}
              runningEnter={runningEnter}
              onKeyDown={(event) => {
                if (
                  event.key === 'Enter' &&
                  !event.shiftKey &&
                  !event.nativeEvent.isComposing &&
                  aui.composer.getState().text.trim().startsWith('/')
                ) {
                  event.preventDefault()
                  const commandText = aui.composer.getState().text
                  const commandInput = event.currentTarget
                  void dispatchChatCommand(commandText, commands).then((result) => {
                    if (result.kind === 'handled' && result.commandId !== 'help') {
                      if (
                        commandInput === composerTextareaRef.current &&
                        aui.composer.getState().text === commandText
                      ) {
                        aui.composer.setText('')
                      }
                    } else if (result.kind === 'blocked') {
                      toast.error(
                        result.reason === 'arguments-not-supported'
                          ? tCommands('argumentsNotSupported')
                          : (result.message ?? tCommands('unknown')),
                      )
                    }
                  })
                  return
                }
                handleGhostKeyDown(event)
                if (!event.defaultPrevented) handleHistoryKeyDown(event)
              }}
              onCompositionStart={() => setComposing(true)}
              onCompositionEnd={() => setComposing(false)}
              className={cn(
                'w-full resize-none bg-transparent px-3.5 py-2.5 text-sm leading-relaxed outline-hidden',
                'placeholder:text-muted-foreground',
                'disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50',
                compact ? 'min-h-10 max-h-32' : 'min-h-11 max-h-40',
              )}
              rows={1}
            />
            {ghostVisible && ghostText ? (
              <ComposerGhostSuggestion text={ghostText} onAccept={acceptGhost} />
            ) : null}
          </div>
        </ChatComposerTriggers>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 px-2 py-1.5">
        <div className="flex min-w-0 flex-wrap items-center gap-1">
          {enableAttachments && (
            <ComposerPrimitive.AddAttachment asChild>
              <Button
                ref={setAttachmentButton}
                type="button"
                size="icon-sm"
                variant="ghost"
                className="text-muted-foreground"
                aria-label={tMsg('attach')}
              >
                <PaperclipIcon className="size-4" />
              </Button>
            </ComposerPrimitive.AddAttachment>
          )}
          <ComposerDictationControl
            availability={dictationAvailability}
            focusKey={focusKey}
            onStart={onDictationStart}
          />
          {conversationId && (
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              className="text-muted-foreground"
              aria-label={tFiles('openPanel')}
              title={tFiles('openPanel')}
              onClick={openFilesPanel}
            >
              <FolderOpenIcon className="size-4" />
            </Button>
          )}
          {conversationId && (
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              aria-pressed={followupEnabled}
              data-moldy-followup-toggle={followupEnabled ? 'on' : 'off'}
              className={followupEnabled ? 'text-primary-strong' : 'text-muted-foreground'}
              aria-label={followupEnabled ? tFollowup('toggleOff') : tFollowup('toggleOn')}
              title={followupEnabled ? tFollowup('toggleOff') : tFollowup('toggleOn')}
              onClick={() => setFollowupEnabled((value) => !value)}
            >
              <WandSparklesIcon className="size-4" />
            </Button>
          )}
        </div>
        <div className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-1.5">
          {showContextGauge && (
            <ContextWindowGauge
              usage={latestTurnUsage}
              contextWindow={contextWindow}
              modelName={modelName}
            />
          )}
          {showContextGauge && hasCost && (
            <span
              className="flex shrink-0 items-center gap-1 moldy-ui-micro tabular-nums text-muted-foreground"
              title={t('sessionCost')}
            >
              <CoinsIcon className="size-3" aria-hidden />
              {formatComposerCost(tokenUsage.cost)}
            </span>
          )}
          <AuiIf condition={(s) => !s.thread.isRunning && !serverQueueSend && !approvalRunId}>
            <ComposerPrimitive.Send asChild>
              <Button type="submit" size="icon-sm" className="rounded-full">
                <SendIcon className="size-4" />
                <span className="sr-only">{t('sendButton')}</span>
              </Button>
            </ComposerPrimitive.Send>
          </AuiIf>
          <AuiIf
            condition={(s) =>
              Boolean(approvalRunId || serverQueueSend) ||
              (s.thread.isRunning && s.thread.capabilities.queue)
            }
          >
            <>
              {!approvalRunId && (
                <QueueSendButton
                  label={tQueue('sendNext')}
                  onSend={sendToQueue}
                  pending={isSubmitting}
                />
              )}
              <ApplyNowControl
                allowRestart={!approvalRunId}
                open={applyNowOpen}
                onOpenChange={setApplyNowOpen}
                steer={runSteer}
                onInterrupt={() => sendToQueue(true)}
                pending={isSubmitting}
              />
            </>
          </AuiIf>
          {canStop && <StopButton onStop={stop} />}
        </div>
      </div>
    </ComposerPrimitive.Root>
  )
}

interface QueueButtonAction {
  readonly onSend: (steer: boolean) => void
  readonly pending: boolean
}

function QueueSendButton({
  label,
  onSend,
  pending,
}: QueueButtonAction & { readonly label: string }) {
  const isEmpty = useAuiState((state) => state.composer.isEmpty)
  return (
    <Button
      type="button"
      size="icon-sm"
      className="rounded-full"
      disabled={isEmpty || pending}
      title={label}
      onClick={() => onSend(false)}
    >
      <SendIcon className="size-4" />
      <span className="sr-only">{label}</span>
    </Button>
  )
}

function StopButton({ onStop }: { readonly onStop: () => Promise<void> }) {
  const tMsg = useTranslations('chat.message')
  const isCanceling = useAtomValue(chatCancelInFlightAtom)
  return (
    <button
      type="button"
      onClick={() => {
        if (!isCanceling) void onStop()
      }}
      disabled={isCanceling}
      aria-label={tMsg('stop')}
      data-moldy-stop-button="true"
      className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-input bg-background px-3 moldy-ui-compact font-medium text-foreground/80 transition-colors hover:bg-accent disabled:pointer-events-none disabled:opacity-50"
    >
      <span aria-hidden className="block size-2.5 rounded-sm bg-foreground/80" />
      {tMsg('stop')}
    </button>
  )
}
