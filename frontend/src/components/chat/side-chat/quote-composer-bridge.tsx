'use client'

import { useEffect, useRef } from 'react'
import { useAui } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { useChatConversationId } from '@/components/chat/conversation-context'
import type { useResourceContextComposer } from '@/lib/chat/context/use-resource-context-composer'
import { mergeResourceContextMetadata } from '@/lib/chat/context/resource-context'
import { useSideChat } from './side-chat-context'
import { useSideChatDraft } from './use-side-chat-draft'

export function QuoteComposerBridge({
  context,
  inputRef,
  queueSend,
}: {
  readonly context: ReturnType<typeof useResourceContextComposer>
  readonly inputRef: React.RefObject<HTMLTextAreaElement | null>
  readonly queueSend?: (steer: boolean) => void
}) {
  const workspace = useSideChat()
  const conversationId = useChatConversationId()
  const aui = useAui()
  const handled = useRef<number | null>(null)
  const t = useTranslations('chat.resourceContext')
  const notes = useTranslations('chat.sideChat')
  useSideChatDraft(conversationId, context.regular, context.notes)
  useEffect(() => {
    const request = workspace?.delivery
    if (!workspace || !request || handled.current === request.id) return
    const targetId = request.target === 'main' ? workspace.mainId : workspace.sideId
    if (!targetId || conversationId !== targetId) return
    handled.current = request.id
    const result = request.annotation
      ? context.addNote(request.annotation)
      : context.add(request.reference)
    if (result.kind === 'limit')
      toast.error(request.annotation ? notes('annotationLimit') : t('limit'))
    else {
      if (request.annotation && result.kind === 'duplicate') toast.info(notes('alreadyAnnotated'))
      if (request.prompt && !aui.composer.getState().text.trim()) {
        aui.composer.setRunConfig({
          custom: mergeResourceContextMetadata(
            aui.composer.getState().runConfig.custom ?? {},
            result.refs,
          ),
        })
        aui.composer.setText(request.prompt)
        if (queueSend) queueSend(false)
        else if (!aui.thread.getState().isRunning) aui.composer.send()
      }
      if (
        request.annotation &&
        request.target === 'main' &&
        workspace.annotationHost?.closest('[aria-modal="true"]')
      ) {
        if (result.kind === 'added') toast.success(notes('annotationAdded'))
      } else inputRef.current?.focus()
    }
    workspace.acknowledge(request.id)
  }, [workspace, conversationId, context, aui, inputRef, queueSend, t, notes])
  return null
}
