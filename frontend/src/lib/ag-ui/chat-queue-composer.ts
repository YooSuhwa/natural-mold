'use client'

import { useCallback, useLayoutEffect, useRef, useSyncExternalStore } from 'react'
import {
  useAui,
  type AppendMessage,
  type Attachment,
  type CompleteAttachment,
} from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { reportClientWarning } from '@/lib/logging/client-logger'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import { isConnectionRequiredFailure } from '@/lib/chat/connection-required-signal'
import type { QueueDraft as Draft } from './chat-queue-draft'
import type { AgUiChatActions } from './chat-action-context'

const isComplete = (attachment: Attachment): attachment is CompleteAttachment =>
  attachment.status.type === 'complete'

const noSubscription = () => () => {}
const idle = () => 'idle' as const

function sameDraft(left: Draft, right: Draft) {
  return (
    left.text === right.text &&
    left.quote === right.quote &&
    left.runConfig === right.runConfig &&
    left.attachments.length === right.attachments.length &&
    left.attachments.every((attachment, index) => attachment.id === right.attachments[index].id)
  )
}

export function useAgUiQueueComposer(
  actions: AgUiChatActions | null,
  conversationId: string | null,
  clearResourceContext?: () => void,
) {
  const aui = useAui()
  const t = useTranslations('chat.queue')
  const gateNotice = useTranslations('chat.page.recovery')
  const active = useRef<AbortController | null>(null)
  const retry = useRef<{ draft: Draft; message: AppendMessage; steer: boolean } | null>(null)
  const state = actions?.queueDraftState
  const policy = actions?.outputPolicyVersion
  const pending = useSyncExternalStore(
    state?.subscribe ?? noSubscription,
    state?.getSnapshot ?? idle,
    idle,
  )

  useLayoutEffect(() => {
    if (!state || typeof pending === 'string' || !state.consume(pending)) return
    if (pending.conversationId !== conversationId || pending.policy !== policy) return
    const composer = aui.composer
    if (!sameDraft(composer.getState(), pending.draft)) return
    clearResourceContext?.()
    composer.setText('', { origin: 'send' })
    composer.setQuote(undefined)
    void composer.clearAttachments().catch((error: unknown) => {
      reportClientWarning('AgUiQueueComposer', 'Could not clear submitted attachments', error)
    })
  }, [aui, clearResourceContext, conversationId, pending, policy, state])

  useLayoutEffect(
    () => () => {
      active.current?.abort()
      active.current = null
      retry.current = null
    },
    [aui, conversationId],
  )

  const sendQueued = useCallback(
    async (steer: boolean) => {
      if (!actions || active.current) return
      const composer = aui.composer
      const draft = composer.getState()
      const thread = aui.thread.getState()
      if (draft.isEmpty || draft.canSend === false || thread.isDisabled) return
      if (!actions.queueDraftState.begin()) return
      const controller = new AbortController()
      active.current = controller
      let accepted = false
      try {
        let submission = retry.current
        if (!submission || steer !== submission.steer || !sameDraft(draft, submission.draft)) {
          const attachments = await Promise.all(
            draft.attachments.map(async (attachment) => {
              if (isComplete(attachment)) return attachment
              if (!actions.attachmentAdapter || attachment.status.type !== 'requires-action') {
                throw new Error('Attachment is not ready for upload')
              }
              return actions.attachmentAdapter.send(attachment, { signal: controller.signal })
            }),
          )
          if (controller.signal.aborted) return
          const selected = new Set(composer.getState().attachments.map((item) => item.id))
          const retained = attachments.filter((_, index) =>
            selected.has(draft.attachments[index].id),
          )
          if (!draft.text.trim() && !retained.length) return
          const message: AppendMessage = {
            role: 'user',
            parentId: thread.messages.at(-1)?.id ?? null,
            sourceId: null,
            createdAt: new Date(),
            content: draft.text ? [{ type: 'text', text: draft.text }] : [],
            attachments: retained,
            runConfig: draft.runConfig,
            metadata: { custom: draft.quote ? { quote: draft.quote } : {} },
          }
          submission = { draft, message, steer }
          retry.current = submission
        }
        await actions.queueDraft(submission.message, steer)
        accepted = true
        if (!controller.signal.aborted) retry.current = null
      } catch (error) {
        if (!controller.signal.aborted) {
          const gate = conversationGateFailureFromError(error)
          if (gate) {
            retry.current = null
            toast.error(gateNotice(gate.notice))
          } else if (isConnectionRequiredFailure(error)) {
            retry.current = null
          } else {
            reportClientWarning('AgUiQueueComposer', 'Could not confirm the queued message', error)
            toast.error(t('failed'))
          }
        }
      } finally {
        if (active.current === controller) active.current = null
        actions.queueDraftState.finish(
          accepted
            ? {
                conversationId,
                policy: actions.outputPolicyVersion,
                draft: {
                  text: draft.text,
                  quote: draft.quote,
                  runConfig: draft.runConfig,
                  attachments: draft.attachments.map(({ id }) => ({ id })),
                },
              }
            : undefined,
        )
      }
    },
    [actions, aui, conversationId, gateNotice, t],
  )

  return { sendQueued, isSubmitting: pending === 'sending' }
}
