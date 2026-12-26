'use client'

import { useCallback, useState, type ComponentProps, type ReactNode } from 'react'
import { ActionBarPrimitive, useAui, useAuiState } from '@assistant-ui/react'
import {
  CheckIcon,
  CopyIcon,
  PencilIcon,
  RotateCcwIcon,
  ThumbsDownIcon,
  ThumbsUpIcon,
} from 'lucide-react'
import { useLocale, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { formatRelativeShort } from '@/lib/utils/format-relative-time'
import { copyTextToClipboard, getMessageCopyText } from '@/components/chat/message-copy'
import { reportClientWarning } from '@/lib/logging/client-logger'
import { useMoldyAgUiActivities } from '@/lib/ag-ui/activity-context'
import { storedChatMessageId, storedFeedbackTarget } from '@/lib/ag-ui/chat-message-identity'
import { useChatConversationId } from '@/components/chat/conversation-context'
import { PinConversationSummaryButton } from '@/components/chat/pin-conversation-summary-button'
import { PartialStreamRecovery } from '@/components/chat/partial-stream-recovery'
import {
  FailedMessageRetryButton,
  useFailedMessageRetryAction,
} from '@/components/chat/failed-message-retry'
import {
  MessageEditComposerInput,
  MessageEditComposerRoot,
  useBranchActionReady,
  useMessageBranchAction,
  useMessageEditComposerControls,
} from '@/components/chat/message-edit-composer'

const MESSAGE_ACTION_CLASS =
  'inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40'

const RETRY_BUTTON_CLASS =
  'inline-flex items-center gap-1.5 self-start rounded-md px-2 py-1 text-xs font-medium underline-offset-2 transition-colors hover:underline disabled:cursor-not-allowed disabled:opacity-40'

export function MessageTimestamp() {
  const tCommon = useTranslations('common')
  const locale = useLocale()
  const createdAt = useAuiState((s) => (s.message as { createdAt?: Date } | undefined)?.createdAt)
  if (!createdAt) return null
  return (
    <span className="ml-1 shrink-0 tabular-nums text-xs text-muted-foreground">
      {formatRelativeShort(createdAt, tCommon('yesterday'), undefined, locale)}
    </span>
  )
}

export function MessageMetaRow({ children }: { readonly children: ReactNode }) {
  return (
    <div
      className="mt-1 flex min-h-7 max-w-full items-center gap-0.5 overflow-hidden opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100"
      data-moldy-message-meta-row="true"
    >
      {children}
    </div>
  )
}

export function CopyButton() {
  const [copied, setCopied] = useState(false)
  const [isCopying, setIsCopying] = useState(false)
  const t = useTranslations('chat.message')
  const label = copied ? t('copied') : t('copy')
  const copyText = useAuiState((s) => getMessageCopyText(s.message?.content))
  const isAssistantRunning = useAuiState(
    (s) => s.message?.role === 'assistant' && s.message.status?.type === 'running',
  )
  const disabled = !copyText || isCopying || isAssistantRunning

  const handleCopy = useCallback(async () => {
    if (disabled) return
    try {
      setIsCopying(true)
      await copyTextToClipboard(copyText)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch (error) {
      reportClientWarning('CopyButton', 'failed to copy message text', error)
    } finally {
      setIsCopying(false)
    }
  }, [copyText, disabled])

  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      disabled={disabled}
      className={MESSAGE_ACTION_CLASS}
      aria-label={t('copyLabel')}
      title={label}
    >
      {copied ? (
        <>
          <CheckIcon className="size-3 text-status-success" />
          <span className="sr-only">{t('copied')}</span>
        </>
      ) : (
        <>
          <CopyIcon className="size-3" />
          <span className="sr-only">{t('copy')}</span>
        </>
      )}
    </button>
  )
}

export function EditButton() {
  const t = useTranslations('chat.message')
  const ready = useBranchActionReady()
  return (
    <ActionBarPrimitive.Edit
      disabled={!ready}
      className={MESSAGE_ACTION_CLASS}
      aria-label={t('edit')}
      title={t('edit')}
    >
      <PencilIcon className="size-3" />
      <span className="sr-only">{t('edit')}</span>
    </ActionBarPrimitive.Edit>
  )
}

function MessageReloadButton(props: ComponentProps<typeof ActionBarPrimitive.Reload>) {
  const aui = useAui()
  const runBranchAction = useMessageBranchAction()
  const ready = useBranchActionReady()
  return (
    <ActionBarPrimitive.Reload
      {...props}
      disabled={props.disabled || !ready}
      onClick={(event) => {
        props.onClick?.(event)
        if (event.defaultPrevented || !runBranchAction) return
        event.preventDefault()
        void runBranchAction('regenerate', (runConfig) => aui.message.reload({ runConfig }))
      }}
    />
  )
}

export function RegenerateButton() {
  const t = useTranslations('chat.message')
  return (
    <MessageReloadButton
      className={MESSAGE_ACTION_CLASS}
      aria-label={t('regenerate')}
      title={t('regenerate')}
    >
      <RotateCcwIcon className="size-3" />
      <span className="sr-only">{t('regenerate')}</span>
    </MessageReloadButton>
  )
}

export function PinSummaryButton() {
  const conversationId = useChatConversationId()
  const t = useTranslations('chat.message')
  return (
    <PinConversationSummaryButton
      conversationId={conversationId}
      pinLabel={t('pinSummary')}
      unpinLabel={t('unpinSummary')}
    />
  )
}

export function RetryButton() {
  const t = useTranslations('chat.message')
  const messageId = useAuiState((s) => s.message?.id)
  const retryResolution = useFailedMessageRetryAction(messageId)
  const content = (
    <>
      <RotateCcwIcon className="size-3.5 shrink-0" />
      <span>{t('retry')}</span>
    </>
  )
  if (retryResolution.kind === 'unavailable') return null
  if (retryResolution.kind !== 'legacy') {
    const retry = retryResolution.retryAction && (
      <FailedMessageRetryButton
        className={RETRY_BUTTON_CLASS}
        label={t('retry')}
        messageId={messageId}
      >
        {content}
      </FailedMessageRetryButton>
    )
    return retryResolution.kind === 'partial' ? (
      <PartialStreamRecovery output={retryResolution.output} retry={retry} />
    ) : (
      retry
    )
  }
  return (
    <MessageReloadButton className={RETRY_BUTTON_CLASS} aria-label={t('retry')} title={t('retry')}>
      {content}
    </MessageReloadButton>
  )
}

export function FeedbackButtons() {
  const t = useTranslations('chat.message')
  const activity = useMoldyAgUiActivities()
  const ready = useAuiState((s) => {
    if (!activity) return true
    if (!s.thread.capabilities.feedback) return false
    const publicId = s.message && storedChatMessageId(s.message)
    return !!publicId && publicId === storedFeedbackTarget(s.message, activity.links)
  })
  const submitted = useAuiState(
    (s) =>
      (s.message?.metadata as { submittedFeedback?: { type: 'positive' | 'negative' } } | undefined)
        ?.submittedFeedback?.type,
  )
  return (
    <>
      <ActionBarPrimitive.FeedbackPositive
        disabled={!ready}
        className={cn(
          MESSAGE_ACTION_CLASS,
          submitted === 'positive'
            ? 'text-primary-strong-text'
            : 'text-muted-foreground hover:text-foreground',
        )}
        aria-label={t('feedbackUp')}
        title={t('feedbackUp')}
      >
        <ThumbsUpIcon className="size-3" />
      </ActionBarPrimitive.FeedbackPositive>
      <ActionBarPrimitive.FeedbackNegative
        disabled={!ready}
        className={cn(
          MESSAGE_ACTION_CLASS,
          submitted === 'negative'
            ? 'text-status-warn'
            : 'text-muted-foreground hover:text-foreground',
        )}
        aria-label={t('feedbackDown')}
        title={t('feedbackDown')}
      >
        <ThumbsDownIcon className="size-3" />
      </ActionBarPrimitive.FeedbackNegative>
    </>
  )
}

export function UserMessageEditor() {
  const t = useTranslations('chat.message')
  const { canCancel, canSend, cancel } = useMessageEditComposerControls()
  return (
    <MessageEditComposerRoot
      canSubmit={canSend}
      className="moldy-chat-card flex flex-col gap-2 p-2"
    >
      <MessageEditComposerInput
        className="min-h-10 w-full resize-none bg-transparent px-2 py-1 text-sm leading-relaxed outline-hidden"
        autoFocus
      />
      <div className="flex items-center justify-end gap-1">
        <Button type="button" size="sm" variant="ghost" disabled={!canCancel} onClick={cancel}>
          {t('editCancel')}
        </Button>
        <Button type="submit" size="sm" disabled={!canSend}>
          {t('editSave')}
        </Button>
      </div>
    </MessageEditComposerRoot>
  )
}
