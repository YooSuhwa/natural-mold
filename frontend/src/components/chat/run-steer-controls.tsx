'use client'

import { useSyncExternalStore } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { FastForwardIcon, XIcon } from 'lucide-react'
import { useLocale, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import {
  MAX_STEER_ATTACHMENTS,
  MAX_STEER_CHARS,
  isUserSteer,
  useRunSteerHistory,
  type useRunSteerSubmission,
} from '@/lib/hooks/use-conversation-run-steers'
import { formatDisplayDateTime } from '@/lib/utils/display-format'

function watchGoalEditor(callback: () => void) {
  window.addEventListener('moldy:goal-editor-change', callback)
  return () => window.removeEventListener('moldy:goal-editor-change', callback)
}

function editableGoalConversation(): string | null {
  return document.getElementById('conversation-goal')?.dataset.steerConversation ?? null
}

export function RunSteerHistory({ conversationId }: { readonly conversationId: string }) {
  const t = useTranslations('chat.runSteer')
  const locale = useLocale()
  const formatTime = (value: string) =>
    formatDisplayDateTime(value, { locale, format: { dateStyle: 'short', timeStyle: 'medium' } })
  const goalConversation = useSyncExternalStore(
    watchGoalEditor,
    editableGoalConversation,
    () => null,
  )
  const { history, inaccessible, hasOlder, older, newer, recent, pageDepth } =
    useRunSteerHistory(conversationId)
  if (inaccessible) return null
  const receipts = (history.data ?? []).filter(isUserSteer)
  if (!receipts.length && !history.isError && pageDepth === 0) return null

  const title = pageDepth ? t('olderHistory') : t('history')
  return (
    <section aria-label={title} className="space-y-1 border-b border-border/60 px-3 py-2">
      <p className="text-xs font-medium">{title}</p>
      {pageDepth > 0 && !receipts.length && !history.isError && (
        <p role="status" className="text-xs text-muted-foreground">
          {history.isPending ? t('loading') : t('noOlder')}
        </p>
      )}
      {history.isError && (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          {t('refreshFailed')}
          <Button type="button" variant="ghost" size="sm" onClick={() => void history.refetch()}>
            {t('refresh')}
          </Button>
        </div>
      )}
      <ol className="max-h-32 space-y-1 overflow-y-auto" aria-live="polite">
        {receipts.map((row) => (
          <li
            key={row.id}
            data-moldy-run-steer-status={row.status}
            className="flex flex-wrap items-baseline gap-x-2 text-xs"
          >
            <span className="font-medium">{t(row.status)}</span>
            <span className="min-w-0 break-words">{row.text}</span>
            {(row.attachment_ids.length > 0 || row.resources.length > 0) && (
              <span className="text-muted-foreground">
                {[
                  row.attachment_ids.length > 0 &&
                    t('attachmentCount', { count: row.attachment_ids.length }),
                  row.resources.length > 0 && t('referenceCount', { count: row.resources.length }),
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </span>
            )}
            <span className="text-muted-foreground">
              {t('receivedAt', { time: formatTime(row.created_at) })}
              {row.applied_at && ' · '}
              {row.applied_at && t('appliedAt', { time: formatTime(row.applied_at) })}
            </span>
            {goalConversation === conversationId && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => {
                  if (editableGoalConversation() !== conversationId) return
                  window.dispatchEvent(
                    new CustomEvent('moldy:review-steer-criterion', {
                      detail: { conversationId, text: row.text },
                    }),
                  )
                }}
              >
                {t('reviewCriterion')}
              </Button>
            )}
          </li>
        ))}
      </ol>
      {(hasOlder || pageDepth > 0) && (
        <div className="flex flex-wrap gap-1">
          {hasOlder && (
            <Button type="button" size="sm" variant="ghost" onClick={older}>
              {t('older')}
            </Button>
          )}
          {pageDepth > 1 && (
            <Button type="button" size="sm" variant="ghost" onClick={newer}>
              {t('newer')}
            </Button>
          )}
          {pageDepth > 0 && (
            <Button type="button" size="sm" variant="ghost" onClick={recent}>
              {t('recent')}
            </Button>
          )}
        </div>
      )}
    </section>
  )
}

export function ApplyNowControl({
  open,
  onOpenChange,
  steer,
  onInterrupt,
  allowRestart = true,
  pending,
}: {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly steer: ReturnType<typeof useRunSteerSubmission>
  readonly allowRestart?: boolean
  readonly onInterrupt: () => void
  readonly pending: boolean
}) {
  const gateNotice = useTranslations('chat.page.recovery')
  const t = useTranslations('chat.applyNow')
  const tSteer = useTranslations('chat.runSteer')
  const isEmpty = useAuiState((state) => state.composer.isEmpty)
  const pendingSend = pending || steer.submitting
  const action = pendingSend
    ? t('sending')
    : steer.retryOriginal
      ? tSteer('retry')
      : steer.held
        ? t('afterApproval')
        : t('sameRun')
  const reason = pendingSend
    ? t('sending')
    : isEmpty
      ? t('empty')
      : !steer.visible
        ? null
        : !steer.textOnly
          ? tSteer('textOnly')
          : steer.attachmentsNotReady
            ? tSteer('attachmentsNotReady')
            : steer.tooManyAttachments
              ? tSteer('tooManyAttachments', { limit: MAX_STEER_ATTACHMENTS })
              : steer.overLimit
                ? tSteer('tooLong', { limit: MAX_STEER_CHARS })
                : steer.held
                  ? t('holdHint')
                  : steer.disabled
                    ? tSteer('unavailable')
                    : null

  return (
    <>
      {open ? (
        <div className="flex flex-wrap items-center gap-1" data-moldy-queue-steer-confirmation>
          {steer.visible && (
            <Button
              type="button"
              size="sm"
              disabled={steer.disabled || pending}
              title={reason ?? action}
              data-moldy-run-steer-send
              onClick={() => {
                steer.send()
                onOpenChange(false)
              }}
            >
              {action}
            </Button>
          )}
          {allowRestart && !steer.held && (
            <Button
              type="button"
              size="sm"
              variant={steer.ready ? 'outline' : 'default'}
              disabled={isEmpty || pending}
              aria-label={t('restart')}
              data-moldy-queue-send-now-new
              autoFocus={!steer.visible}
              onClick={() => {
                onInterrupt()
                onOpenChange(false)
              }}
            >
              <FastForwardIcon className="size-3.5" />
              {t('restart')}
            </Button>
          )}
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            aria-label={t('cancel')}
            onClick={() => onOpenChange(false)}
          >
            <XIcon className="size-3.5" />
          </Button>
        </div>
      ) : (
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="rounded-full"
          disabled={isEmpty || pendingSend || (steer.held && steer.disabled)}
          title={reason ?? t('label')}
          data-moldy-queue-steer-new
          onClick={() => (steer.held ? steer.send() : onOpenChange(true))}
        >
          <FastForwardIcon className="size-4" />
          {steer.held || pendingSend ? action : t('label')}
        </Button>
      )}
      {reason && (
        <span role="status" className="text-xs text-muted-foreground">
          {reason}
        </span>
      )}
      {steer.errorMessage && (
        <span role="status" className="text-xs text-destructive">
          {steer.gateNotice ? gateNotice(steer.gateNotice) : tSteer(steer.errorMessage)}
        </span>
      )}
    </>
  )
}
