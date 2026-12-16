'use client'

import { DocumentRetryActions } from './context/document-retry'
import { WorkingDocumentBar } from './context/working-document'
import { useRailArtifact } from '@/lib/hooks/use-rail-artifact'
import { useWorkingDocument } from '@/lib/hooks/use-working-document'
import { DocumentEditor } from './context/document-editor'
import { useCallback, useContext, useMemo, useRef, useState } from 'react'
import { AuiIf, ComposerPrimitive, useAui, useAuiState } from '@assistant-ui/react'
import { CoinsIcon, FolderOpenIcon, PaperclipIcon, SendIcon, WandSparklesIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { useAtom, useAtomValue, useSetAtom } from 'jotai'
import { IconButton } from '@/components/shared/icon-button'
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
import { ApprovalShortcut } from './approval-navigation'
import { ImeSafeComposerInput } from '@/components/chat/ime-safe-composer-input'
import { ComposerGhostSuggestion } from '@/components/chat/composer-ghost-suggestion'
import { useComposerHistory } from '@/components/chat/use-composer-history'
import { useFollowupGhost } from '@/components/chat/use-followup-ghost'
import { useFollowupSuggestion } from '@/components/chat/use-followup-suggestion'
import { DraftConversationId, useChatConversationId } from '@/components/chat/conversation-context'
import { AgUiChatActionContext } from '@/lib/ag-ui/chat-action-context'
import { useAgUiQueueComposer } from '@/lib/ag-ui/chat-queue-composer'
import { useInvalidateFilesOnRunComplete } from '@/components/chat/use-files-run-sync'
import { formatComposerCost, TokenBar } from '@/components/chat/assistant-composer-usage'
import { AttachmentChip } from '@/components/chat/assistant-composer-attachment'
import { ComposerDictationControl } from '@/components/chat/composer-dictation-control'
import type { DictationAvailability } from '@/components/chat/use-browser-dictation'
import { ApplyNowControl, RunSteerHistory } from '@/components/chat/run-steer-controls'
import { useOptionalServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-context'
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
import { ConnectionComposerBridge } from '@/components/chat/connection/start-connection-card'
import { useSideChat } from '@/components/chat/side-chat/side-chat-context'
import { DocumentAnnotationChip } from '@/components/chat/side-chat/document-annotation-chip'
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
  readonly enableComposerResources?: boolean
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
  enableComposerResources = true,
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
  const resourceConversationId = enableComposerResources ? conversationId : null
  useInvalidateFilesOnRunComplete(resourceConversationId)
  const composerTextareaRef = useRef<HTMLTextAreaElement | null>(null)
  const uploadPicker = useRef<HTMLInputElement>(null)
  const [attachmentButton, setAttachmentButton] = useState<HTMLButtonElement | null>(null)
  const aui = useAui()
  const isRunning = useAuiState((state) => state.thread.isRunning)
  const sideChat = useSideChat()
  const isSideChat = !!sideChat?.sideId && conversationId === sideChat.sideId
  const isDraft = useContext(DraftConversationId) === conversationId
  const working = useWorkingDocument(
    isSideChat || isDraft ? '' : (resourceConversationId ?? ''),
    isRunning,
  )
  const rail = useAtomValue(chatRightRailAtom)
  const preview =
    rail.mode === 'artifacts' &&
    rail.artifacts.conversationId === resourceConversationId &&
    rail.artifacts.view === 'preview'
      ? rail.artifacts
      : undefined
  const opened = useRailArtifact(preview)
  const implicit =
    working.loaded &&
    opened?.version_id &&
    opened.conversation_id === resourceConversationId &&
    opened.id === preview?.selectedArtifactId &&
    ['xlsx', 'docx', 'hwpx', 'pptx'].includes(opened.extension?.toLowerCase() ?? '')
      ? {
          kind: 'artifact' as const,
          id: opened.id,
          version_id: opened.version_id,
          label: opened.display_name,
        }
      : undefined
  const hasAttachments = useAuiState((s) => !!s.composer.attachments?.length)
  const resourceContext = useResourceContextComposer(
    resourceContextResetKey,
    isSideChat ? sideChat.draft.current?.references : undefined,
    hasAttachments ? undefined : (working.reference ?? implicit),
    isSideChat ? sideChat.draft.current?.notes : undefined,
  )
  const queueController = useOptionalServerMessageQueueController()
  const agUi = useContext(AgUiChatActionContext)
  const { sendQueued, isSubmitting } = useAgUiQueueComposer(
    agUi,
    conversationId,
    resourceContext.clear,
  )
  const steerTarget = useContext(ChatSteerTargetContext)
  const approvalRunId = enableRunSteer && steerAllowed ? steerTarget?.approvalRunId : undefined
  const serverQueueSend =
    enableMessageQueue && agUi && (agUi.shouldQueue || isRunning || isSubmitting)
      ? sendQueued
      : undefined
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
  const runSteer = useRunSteerSubmission(
    conversationId ?? '',
    resourceContext.references,
    enableRunSteer && Boolean(conversationId) && steerAllowed,
    approvalRunId,
    { attachmentAdapter: agUi?.attachmentAdapter, clearReferences: resourceContext.clear },
  )
  const [applyNowOpen, setApplyNowOpen] = useState(false)
  const applyNow = () => {
    if (aui.composer.getState().isEmpty || runSteer.submitting) return
    if (runSteer.ready) runSteer.send()
    else if (enableMessageQueue && !approvalRunId) setApplyNowOpen(true)
  }
  const runtimeQueue = useAuiState(
    (s) => enableMessageQueue && s.thread.isRunning && s.thread.capabilities.queue,
  )
  const steerOnly = !enableMessageQueue && enableRunSteer && steerAllowed && isRunning
  if (applyNowOpen && !steerOnly && !approvalRunId && !serverQueueSend && !runtimeQueue)
    setApplyNowOpen(false)
  const runningEnter = useMySettingValue(CHAT_RUNNING_ENTER) === 'steer' ? 'steer' : 'queue'
  const keySend =
    approvalRunId || steerOnly
      ? applyNow
      : serverQueueSend || runtimeQueue
        ? (now: boolean) => (now && enableRunSteer ? applyNow() : sendToQueue(false))
        : undefined
  const resourceCandidates = useResourceContextCandidates({
    conversationId: resourceConversationId,
    linkedSkills,
    enabled: enableComposerResources,
  })
  useFollowupSuggestion(resourceConversationId)
  const [followupEnabled, setFollowupEnabled] = useAtom(followupEnabledAtom)
  const { ghostText, handleGhostKeyDown, acceptGhost } = useFollowupGhost(
    resourceConversationId,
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
        openFilesRail: resourceConversationId ? openFilesPanel : undefined,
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
    resourceConversationId,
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
        approvalRunId || serverQueueSend || isRunning
          ? (event) => {
              event.preventDefault()
              if (approvalRunId || steerOnly) applyNow()
              else void serverQueueSend?.(false)
            }
          : undefined
      }
    >
      {enableMessageQueue && queueController ? (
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
      {enableComposerResources && !isRunning && (
        <>
          {working.doc && (
            <WorkingDocumentBar
              working={working}
              paused={
                hasAttachments ||
                resourceContext.references.length >= 8 ||
                resourceContext.references.some(
                  (r) =>
                    r.kind === 'file' ||
                    (r.kind === 'artifact' && r.version_id !== working.doc?.version_id),
                )
              }
            />
          )}
          {resourceConversationId && (
            <DocumentEditor
              key={resourceConversationId}
              conversationId={resourceConversationId}
              selected={resourceContext.regular}
              add={resourceContext.add}
              update={resourceContext.update}
            />
          )}
          <DocumentRetryActions selected={resourceContext.references} add={resourceContext.add} />
        </>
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
            references={resourceContext.regular.filter((reference) => !isMessageQuote(reference))}
            labels={categoryLabels}
            removeLabel={(label) => tContext('remove', { label })}
            onRemove={resourceContext.remove}
          />
          <QuoteComposerBridge
            context={resourceContext}
            inputRef={composerTextareaRef}
            queueSend={serverQueueSend}
          />
          <ConnectionComposerBridge
            addReference={resourceContext.add}
            queueSend={serverQueueSend}
            sendQueued={agUi && enableMessageQueue ? sendQueued : undefined}
          />
          {resourceContext.notes.length > 0 && (
            <DocumentAnnotationChip
              notes={resourceContext.notes}
              onChange={resourceContext.setNotes}
              host={isSideChat ? null : sideChat?.annotationHost}
            />
          )}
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
              aria-label={t('placeholder')}
              placeholder={ghostVisible ? '' : t('placeholder')}
              submitMode="enter"
              enableRuntimeQueue={enableMessageQueue}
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
            <ApprovalShortcut />
            {ghostVisible && ghostText ? (
              <ComposerGhostSuggestion text={ghostText} onAccept={acceptGhost} />
            ) : null}
          </div>
        </ChatComposerTriggers>
      </div>
      <div
        data-composer-actions
        className="flex flex-wrap items-center justify-between gap-2 px-2 py-1.5"
      >
        <div className="flex min-w-0 flex-wrap items-center gap-1">
          {enableAttachments && agUi?.attachmentAdapter ? (
            <>
              <input
                key={conversationId}
                hidden
                aria-label={tMsg('attach')}
                ref={uploadPicker}
                type="file"
                accept={agUi.attachmentAdapter.accept}
                multiple
                onChange={(event) => {
                  const files = Array.from(event.currentTarget.files ?? [])
                  event.currentTarget.value = ''
                  for (const file of files) {
                    void aui.composer
                      .addAttachment(file)
                      .catch(() => toast.error(tMsg('attachFailed')))
                  }
                }}
              />
              <IconButton
                ref={setAttachmentButton}
                type="button"
                size="icon-sm"
                variant="ghost"
                className="text-muted-foreground"
                label={tMsg('attach')}
                onClick={() => uploadPicker.current?.click()}
              >
                <PaperclipIcon className="size-4" />
              </IconButton>
            </>
          ) : (
            enableAttachments && (
              <ComposerPrimitive.AddAttachment asChild>
                <IconButton
                  ref={setAttachmentButton}
                  type="button"
                  size="icon-sm"
                  variant="ghost"
                  className="text-muted-foreground"
                  label={tMsg('attach')}
                >
                  <PaperclipIcon className="size-4" />
                </IconButton>
              </ComposerPrimitive.AddAttachment>
            )
          )}
          <ComposerDictationControl
            availability={dictationAvailability}
            focusKey={focusKey}
            onStart={onDictationStart}
          />
          {resourceConversationId && (
            <IconButton
              type="button"
              size="icon-sm"
              variant="ghost"
              className="text-muted-foreground"
              label={tFiles('openPanel')}
              onClick={openFilesPanel}
            >
              <FolderOpenIcon className="size-4" />
            </IconButton>
          )}
          {resourceConversationId && (
            <IconButton
              type="button"
              size="icon-sm"
              variant="ghost"
              aria-pressed={followupEnabled}
              data-moldy-followup-toggle={followupEnabled ? 'on' : 'off'}
              className={followupEnabled ? 'text-primary-strong-text' : 'text-muted-foreground'}
              label={followupEnabled ? tFollowup('toggleOff') : tFollowup('toggleOn')}
              onClick={() => setFollowupEnabled((value) => !value)}
            >
              <WandSparklesIcon className="size-4" />
            </IconButton>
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
              className="flex shrink-0 items-center gap-1 text-xs tabular-nums text-muted-foreground"
              title={t('sessionCost')}
            >
              <CoinsIcon className="size-3" aria-hidden />
              {formatComposerCost(tokenUsage.cost)}
            </span>
          )}
          <AuiIf condition={(s) => !s.thread.isRunning && !serverQueueSend && !approvalRunId}>
            <ComposerPrimitive.Send asChild>
              <IconButton
                type="submit"
                variant="default"
                label={t('sendButton')}
                size="icon-sm"
                className="rounded-full"
              >
                <SendIcon className="size-4" />
              </IconButton>
            </ComposerPrimitive.Send>
          </AuiIf>
          {(approvalRunId || steerOnly || serverQueueSend || runtimeQueue) && (
            <>
              {enableMessageQueue && !approvalRunId && (
                <QueueSendButton
                  label={tQueue('sendNext')}
                  onSend={sendToQueue}
                  pending={isSubmitting}
                />
              )}
              {enableRunSteer && (enableMessageQueue || runSteer.visible) && (
                <ApplyNowControl
                  allowRestart={enableMessageQueue && !approvalRunId}
                  open={applyNowOpen}
                  onOpenChange={setApplyNowOpen}
                  steer={runSteer}
                  onInterrupt={() => sendToQueue(true)}
                  pending={isSubmitting}
                />
              )}
            </>
          )}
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
    <IconButton
      type="button"
      variant="default"
      label={label}
      size="icon-sm"
      className="rounded-full"
      disabled={isEmpty || pending}
      onClick={() => onSend(false)}
    >
      <SendIcon className="size-4" />
    </IconButton>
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
      className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-input bg-background px-3 text-xs font-medium text-foreground/80 transition-colors hover:bg-accent disabled:pointer-events-none disabled:opacity-50"
    >
      <span aria-hidden className="block size-2.5 rounded-sm bg-foreground/80" />
      {tMsg('stop')}
    </button>
  )
}
