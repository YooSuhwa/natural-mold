'use client'

import { ComposerPrimitive, useAui } from '@assistant-ui/react'
import { RotateCcwIcon } from 'lucide-react'
import { useContext } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import {
  conversationGateFailure,
  conversationGateFailureFromError,
} from '@/lib/chat-runs/conversation-gate-error'
import {
  MAX_STEER_ATTACHMENTS,
  MAX_STEER_CHARS,
  useApplyQueuedInstruction,
} from '@/lib/hooks/use-conversation-run-steers'
import { useSteerAttachmentsEnabled } from '@/lib/hooks/use-feature-settings'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { useInboxMessageHeader } from '@/components/chat/inbox-message-note'
import { useConnectionCopy } from '@/components/chat/connection/use-connection-copy'
import { useTrackedConnectionWaits } from '@/components/chat/connection/use-connection-waits'
import { AgUiChatActionContext } from '@/lib/ag-ui/chat-action-context'
import { CONNECTION_REQUIRED_OPERATION } from '@/lib/chat/connection-required-signal'
import { awaitsOwnConnection, connectionHeldInputIds } from '@/lib/chat/connection-wait'
import { isAgentInboxSource, parseInboxMessage } from '@/lib/chat/inbox-message'
import { queueInputText, queueItemText } from '@/lib/chat/message-queue/queue-message-projection'
import {
  useServerMessageQueueController,
  useServerMessageQueueSnapshot,
} from '@/lib/chat/message-queue/server-message-queue-context'
import { useWatchForQueueArrivals } from '@/lib/chat/message-queue/use-server-message-queue'
import { useAgentInboxSteers } from '@/lib/hooks/use-conversation-inbox'
import { ServerMessageQueueItem } from './server-message-queue-item'

export type MessageQueueLabels = {
  readonly title: string
  readonly paused: string
  readonly resume: string
  readonly edit: string
  readonly save: string
  readonly cancelEdit: string
  readonly remove: string
  readonly steer: string
  readonly steerAction: string
  readonly sendNow: string
  readonly cancelSteer: string
  readonly moreActions: string
  readonly moveUp: string
  readonly moveDown: string
  readonly sending: string
  readonly queued: string
  readonly applied: string
  readonly failed: string
  readonly restore: string
}

export function ServerMessageQueuePanel({
  labels,
  steerRunId,
  waitingForApproval = false,
  conversationId,
  watching = false,
}: {
  readonly labels: MessageQueueLabels
  readonly steerRunId?: string | null
  readonly waitingForApproval?: boolean
  readonly conversationId?: string | null
  readonly watching?: boolean
}) {
  const gateNotice = useTranslations('chat.page.recovery')
  const t = useTranslations('chat.applyNow')
  const tSteer = useTranslations('chat.runSteer')
  const tInbox = useTranslations('chat.inboxMessage')
  const inboxHeader = useInboxMessageHeader()
  const connectionCopy = useConnectionCopy()
  const agentSteers = useAgentInboxSteers(conversationId, watching) ?? []
  const applyQueued = useApplyQueuedInstruction()
  const steerAttachmentsEnabled = useSteerAttachmentsEnabled()
  const controller = useServerMessageQueueController()
  const snapshot = useServerMessageQueueSnapshot()
  const connectionWaits = useTrackedConnectionWaits()
  useWatchForQueueArrivals(conversationId, controller, snapshot, connectionWaits)
  const aui = useAui()
  const agUi = useContext(AgUiChatActionContext)
  const pending = snapshot.items.filter((item) => item.status === 'pending')
  const ordinary = pending.filter((item) => item.priority < 100)
  const held = connectionHeldInputIds(snapshot.items, connectionWaits)
  const rejected = snapshot.rejectedSubmission
  const restoreRejected = async (): Promise<void> => {
    if (!rejected) return
    const currentComposer = aui.composer.getState()
    const currentText = currentComposer.text
    const rejectedText = rejected.message.content
      .filter(
        (part): part is Extract<(typeof rejected.message.content)[number], { type: 'text' }> =>
          part.type === 'text',
      )
      .map((part) => part.text)
      .join('\n')
    aui.composer.setText(
      rejectedText && currentText ? `${rejectedText}\n${currentText}` : rejectedText || currentText,
    )
    const rejectedRunConfig = rejected.message.runConfig
    aui.composer.setRunConfig({
      ...rejectedRunConfig,
      ...currentComposer.runConfig,
      custom: {
        ...rejectedRunConfig?.custom,
        ...currentComposer.runConfig.custom,
      },
    })
    await Promise.all(
      (rejected.message.attachments ?? []).map((attachment) =>
        aui.composer.addAttachment({
          id: attachment.id,
          type: attachment.type,
          name: attachment.name,
          contentType: attachment.contentType,
          content: attachment.content,
        }),
      ),
    )
    controller.dismissRejectedSubmission()
  }
  const connectionRefused =
    snapshot.lastOperation.kind === 'failed' &&
    snapshot.lastOperation.message === CONNECTION_REQUIRED_OPERATION
  if (
    pending.length === 0 &&
    agentSteers.length === 0 &&
    !snapshot.queuePaused &&
    (snapshot.lastOperation.kind === 'idle' ||
      snapshot.lastOperation.kind === 'settled' ||
      connectionRefused)
  ) {
    return null
  }

  function agentInput(source: string, text: string) {
    if (!isAgentInboxSource(source)) return null
    const parsed = parseInboxMessage(text)
    return { label: inboxHeader(parsed ?? { source }), body: parsed?.body ?? text }
  }

  function renderItem(id: string, text: string) {
    const index = ordinary.findIndex((item) => item.id === id)
    const item = ordinary[index]
    const input = pending.find((row) => row.id === id)
    const unavailable = input?.selection_unavailable === true
    const allowed = unavailable ? [] : input?.protected_text_actions
    const steerable =
      (!allowed || allowed.includes('apply')) &&
      steerRunId &&
      item?.source === 'chat' &&
      !item.checkpoint_id &&
      (steerAttachmentsEnabled
        ? item.attachment_ids.length <= MAX_STEER_ATTACHMENTS
        : !item.attachment_ids.length && !item.resource_context?.length) &&
      text.trim() &&
      Array.from(text.trim()).length <= MAX_STEER_CHARS
    const apply = steerable
      ? async () => {
          try {
            if ((await applyQueued(item, steerRunId)) === 'attachmentsDisabled') {
              toast.error(tSteer('attachmentsDisabled'))
            }
          } catch (error) {
            const gate = conversationGateFailureFromError(error)
            toast.error(gate ? gateNotice(gate.notice) : labels.failed)
          } finally {
            await controller.refresh()
          }
        }
      : undefined
    const sent = item ? agentInput(item.source, text) : null
    const connection =
      input && awaitsOwnConnection(input, connectionWaits)
        ? { waiting: true, label: connectionCopy.queueWaiting() }
        : held.has(id)
          ? { waiting: false, label: connectionCopy.queueBlocked() }
          : undefined
    return (
      <ServerMessageQueueItem
        key={`${id}:${item?.revision}:${steerRunId ?? ''}:${unavailable}`}
        apply={apply}
        sameRunLabel={t('sameRun')}
        allowRestart={
          !waitingForApproval &&
          (!allowed ||
            (allowed.includes('promote') && input?.expected_predecessor_run_id !== undefined))
        }
        allowEdit={!allowed || allowed.includes('queue_edit')}
        id={id}
        text={unavailable ? t('selectionUnavailable') : (sent?.body ?? text)}
        sourceLabel={sent?.label}
        labels={labels}
        previousId={index > 0 ? ordinary[index - 1].id : undefined}
        nextId={index >= 0 ? ordinary[index + 1]?.id : undefined}
        actions={index < 0 ? 'promoted' : agUi || unavailable ? 'server' : 'runtime'}
        connection={connection}
      />
    )
  }

  const gate =
    snapshot.lastOperation.kind === 'failed'
      ? conversationGateFailure(snapshot.lastOperation.message)
      : undefined
  const operationLabel =
    snapshot.lastOperation.kind === 'sending'
      ? labels.sending
      : snapshot.lastOperation.kind === 'reconciling'
        ? labels.sending
        : snapshot.lastOperation.kind === 'queued'
          ? labels.queued
          : snapshot.lastOperation.kind === 'applied'
            ? labels.applied
            : snapshot.lastOperation.kind === 'failed' && !connectionRefused
              ? gate
                ? gateNotice(gate.notice)
                : labels.failed
              : null

  return (
    <section className="border-b border-border/60 px-2.5 py-2" data-moldy-message-queue>
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <p className="text-xs font-medium text-foreground/80">{labels.title}</p>
          {operationLabel ? (
            <span className="truncate text-xs text-muted-foreground" aria-live="polite">
              {operationLabel}
            </span>
          ) : null}
        </div>
        {snapshot.queuePaused ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-moldy-queue-resume
            onClick={() => void controller.resume()}
          >
            <RotateCcwIcon className="size-3.5" />
            {labels.resume}
          </Button>
        ) : null}
      </div>
      {snapshot.queuePaused ? (
        <p className="mb-1.5 text-xs text-muted-foreground">{labels.paused}</p>
      ) : null}
      <ul className="max-h-32 space-y-1.5 overflow-y-auto sm:max-h-40">
        {rejected ? (
          <li className="flex items-center justify-between gap-2 rounded-lg border border-destructive/30 px-2 py-1.5">
            <span className="truncate text-xs text-muted-foreground">
              {rejected.message.content
                .filter((part) => part.type === 'text')
                .map((part) => part.text)
                .join('\n')}
            </span>
            {snapshot.lastOperation.kind === 'failed' ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => void restoreRejected()}
              >
                {labels.restore}
              </Button>
            ) : null}
          </li>
        ) : null}
        {agentSteers.map((row) => {
          const sent = agentInput(row.source, row.text ?? '')
          const placement =
            row.status === 'needs_review'
              ? 'needs_review'
              : row.placement === 'held'
                ? 'held'
                : 'running'
          return (
            <li
              key={row.id}
              className="moldy-muted-panel flex flex-wrap items-start gap-2 px-2.5 py-2"
              data-moldy-inbox-item={row.id}
            >
              <div className="flex min-w-0 flex-1 flex-col items-start gap-1">
                <Badge variant="outline">{sent?.label}</Badge>
                <span className="line-clamp-2 text-sm text-foreground">{sent?.body}</span>
              </div>
              <span className="shrink-0 text-xs text-muted-foreground">
                {tInbox(`placement.${placement}`)}
              </span>
            </li>
          )
        })}
        {agUi ? (
          pending.map((item) => renderItem(item.id, queueInputText(item)))
        ) : (
          <ComposerPrimitive.Queue>
            {({ queueItem }) => renderItem(queueItem.id, queueItemText(queueItem))}
          </ComposerPrimitive.Queue>
        )}
      </ul>
    </section>
  )
}
