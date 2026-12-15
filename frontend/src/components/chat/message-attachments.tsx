'use client'
import { DocumentPanel } from '@/components/artifacts/document-panel'

import { useMemo, useState } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { EyeOffIcon, FileIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ExtractedText, HangulAttachmentPreview } from './artifacts/hangul-attachment-preview'
import { ArtifactPreview } from '@/components/chat/artifacts/artifact-preview'
import { ChatImage } from '@/components/chat/chat-image'
import { attachmentToArtifactSummary } from '@/lib/chat/attachment-to-artifact'
import { getAttachmentTextPreview } from '@/lib/chat/attachment-preview'
import { useChatConversationId } from '@/components/chat/conversation-context'
import { useMoldyAgUiActivities } from '@/lib/ag-ui/activity-context'
import {
  findChatMessageLink,
  storedChatMessageId,
  wireChatMessageId,
} from '@/lib/ag-ui/chat-message-identity'
import { useConversationFiles } from '@/lib/hooks/use-conversation-files'
import type { ChatImageDescription, FileItem, MessageAttachmentBrief } from '@/lib/types'

export function fileItemToBrief(file: FileItem): MessageAttachmentBrief {
  return {
    id: file.id,
    filename: file.name,
    mime_type: file.mime_type,
    size_bytes: file.size_bytes ?? 0,
    url: file.preview_url,
  }
}

export function AttachmentPreviewDialog({
  brief,
  target,
  open,
  onOpenChange,
}: {
  brief: MessageAttachmentBrief
  target?: string
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const conversation = useChatConversationId()
  const artifact = attachmentToArtifactSummary(brief)
  const hangul = ['application/x-hwp', 'application/x-hwpx'].includes(brief.mime_type)
  const textOnly = [
    'application/x-hwpml',
    'application/vnd.oasis.opendocument.text',
    'application/vnd.ms-powerpoint',
  ].includes(brief.mime_type)
  const preview = textOnly ? (
    <ExtractedText id={brief.id} />
  ) : (
    <DocumentPanel upload artifact={artifact} target={target ?? conversation}>
      <ArtifactPreview artifact={artifact} textLoader={() => getAttachmentTextPreview(brief.id)} />
    </DocumentPanel>
  )
  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      size="xl"
      height="auto"
      className="moldy-dialog-attachment-preview"
    >
      <DialogShell.Header title={<span className="truncate">{brief.filename}</span>} />
      <DialogShell.Body className="min-h-0 overflow-auto">
        {open &&
          (hangul ? (
            <HangulAttachmentPreview key={brief.id} id={brief.id}>
              {preview}
            </HangulAttachmentPreview>
          ) : (
            preview
          ))}
      </DialogShell.Body>
    </DialogShell>
  )
}

export function MessageAttachmentItem({ brief }: { brief: MessageAttachmentBrief }) {
  const tMessageArtifacts = useTranslations('chat.message.artifacts')
  const [open, setOpen] = useState(false)

  const openLabel = tMessageArtifacts('openLabel', { name: brief.filename })
  if (brief.mime_type.startsWith('image/')) {
    return <ChatImage src={brief.url} alt={brief.filename} openLabel={openLabel} />
  }

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={openLabel}
        title={brief.filename}
        className="moldy-card-hover inline-flex max-w-56 items-center gap-2 rounded-lg border border-border bg-muted/40 px-2.5 py-2 text-left transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="flex size-7 shrink-0 items-center justify-center rounded-md border border-border bg-background text-muted-foreground">
          <FileIcon className="size-3.5" />
        </span>
        <span className="min-w-0 truncate text-xs text-foreground">{brief.filename}</span>
      </button>
      <AttachmentPreviewDialog brief={brief} open={open} onOpenChange={setOpen} />
    </>
  )
}

const descriptionReasons = {
  policy_denied: 'policyDenied',
  unavailable: 'unavailable',
  size_limit: 'sizeLimit',
  budget: 'budget',
  timeout: 'timeout',
  invalid_image: 'invalidImage',
  provider_error: 'providerError',
  pending: 'pending',
  unconfirmed: 'unconfirmed',
} as const

function ImageDescription({ description }: { description: ChatImageDescription }) {
  const t = useTranslations('chat.message.artifacts.imageDescription')
  if (description.status === 'ready') {
    return (
      <div className="max-w-prose space-y-1 break-words text-left text-sm">
        <p className="font-medium">{t('heading')}</p>
        <p className="whitespace-pre-wrap">{description.text}</p>
      </div>
    )
  }

  const reason = Object.hasOwn(descriptionReasons, description.reason)
    ? descriptionReasons[description.reason as keyof typeof descriptionReasons]
    : 'failed'
  return <p className="text-xs max-w-prose text-left text-muted-foreground">{t(reason)}</p>
}

const NOT_SENT_REASONS = {
  image_no_vision: 'notSentNoVision',
  unsupported: 'notSentUnsupported',
} as const

export function AttachmentModelInputNote({ modelInput }: { modelInput?: string | null }) {
  const t = useTranslations('chat.message.artifacts')
  const reason =
    modelInput && modelInput in NOT_SENT_REASONS
      ? NOT_SENT_REASONS[modelInput as keyof typeof NOT_SENT_REASONS]
      : null
  if (!reason) return null
  return (
    <span title={t(reason)} className="text-xs inline-flex items-center gap-1 text-status-warn">
      <EyeOffIcon className="size-3" aria-hidden />
      {t('notSent')}
      <span className="sr-only">: {t(reason)}</span>
    </span>
  )
}

export function UserMessageAttachments() {
  const conversationId = useChatConversationId()
  const activity = useMoldyAgUiActivities()
  const messageId = useAuiState((s) => {
    const message = s.message
    if (message?.role !== 'user') return null
    if (!activity) return storedChatMessageId(message) ?? message.id
    if (activity.conversationId !== conversationId) return null
    const link = findChatMessageLink(message, activity.links)
    if (link) return link.uiMessageId ?? link.messageId
    const wire = wireChatMessageId(message)
    if (activity.links.some((entry) => entry.messageId === wire)) return null
    return wire
  })
  const { data, error } = useConversationFiles(conversationId)
  const files = useMemo(() => {
    if (!messageId) return []
    return (data ?? []).flatMap((file) => {
      if (file.source !== 'attached') return []
      const uses = file.image_description_uses
      const exact = uses?.find((entry) => entry.message_id === messageId)
      const runtime = exact ? [] : uses?.filter((entry) => entry.runtime_message_id === messageId)
      const use = exact ?? (runtime?.length === 1 ? runtime[0] : undefined)
      if (!use && file.message_id !== messageId) return []
      const description = uses === undefined ? file.image_description : use?.image_description
      return [{ file, description }]
    })
  }, [data, messageId])

  const status = error && 'status' in error ? error.status : null
  const lostAccess = typeof status === 'number' && [401, 403, 404, 410].includes(status)
  if (lostAccess || files.length === 0) return null
  return (
    <div className="mt-1.5 flex flex-wrap justify-end gap-1.5">
      {files.map(({ file, description }) => (
        <div key={file.id} className="inline-flex min-w-0 max-w-full flex-col items-end gap-0.5">
          <MessageAttachmentItem brief={fileItemToBrief(file)} />
          {!error && file.mime_type.startsWith('image/') && description ? (
            <ImageDescription description={description} />
          ) : (
            <AttachmentModelInputNote modelInput={file.model_input} />
          )}
        </div>
      ))}
    </div>
  )
}
