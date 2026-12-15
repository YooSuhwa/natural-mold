'use client'
import { ChatConversationContext } from '@/components/chat/conversation-context'
import { DocumentPanel } from '@/components/artifacts/document-panel'

import { useMemo, useState } from 'react'
import { useAtomValue, useSetAtom } from 'jotai'
import { DownloadIcon, FileIcon, ImageIcon } from 'lucide-react'
import { useLocale, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { ArtifactPreview } from '@/components/chat/artifacts/artifact-preview'
import { AttachmentPreviewDialog } from '@/components/chat/message-attachments'
import { JumpToMessageButton } from '@/components/chat/right-rail/jump-to-message'
import { useConversationArtifacts } from '@/lib/hooks/use-conversation-artifacts'
import { useConversationFileDenial } from '@/lib/hooks/use-conversation-file-access'
import { useConversationFiles } from '@/lib/hooks/use-conversation-files'
import { useRecordArtifactOpened } from '@/lib/hooks/use-artifact-library'
import { chatArtifactsAtom, selectChatArtifactAtom } from '@/lib/stores/chat-artifacts'
import { chatRightRailAtom, type ArtifactsPayload } from '@/lib/stores/chat-right-rail'
import { openExternalUrl } from '@/lib/browser/window-open'
import type { ArtifactSummary, FileItem, MessageAttachmentBrief } from '@/lib/types'
import { cn, resolveImageUrl } from '@/lib/utils'
import { formatDisplayBytes, formatDisplayDateTime } from '@/lib/utils/display-format'
import { parseTimestamp } from '@/lib/utils/format-relative-time'

import { useRailArtifact } from '@/lib/hooks/use-rail-artifact'

interface Props {
  payload: ArtifactsPayload
}

type NamePosition = { index: number; count: number }

function repeatedNames(items: readonly ArtifactSummary[]) {
  const groups = new Map<string, ArtifactSummary[]>()
  for (const artifact of items) {
    const name = artifact.display_name.normalize('NFC')
    const group = groups.get(name)
    if (group) group.push(artifact)
    else groups.set(name, [artifact])
  }

  const positions = new Map<string, NamePosition>()
  for (const group of groups.values()) {
    if (group.length < 2) continue
    group.sort((a, b) => {
      const diff = parseTimestamp(a.created_at).getTime() - parseTimestamp(b.created_at).getTime()
      return diff || a.id.localeCompare(b.id)
    })
    group.forEach(({ id }, index) => positions.set(id, { index: index + 1, count: group.length }))
  }
  return positions
}

function focusReturnedFile(button: HTMLButtonElement | null) {
  button?.focus()
}

function GeneratedFileRow({
  artifact,
  position,
  active,
  restoreFocus,
  onSelect,
}: {
  artifact: ArtifactSummary
  position?: NamePosition
  active: boolean
  restoreFocus: boolean
  onSelect: (artifact: ArtifactSummary) => void
}) {
  const t = useTranslations('chat.rightRail.artifacts')
  const tFiles = useTranslations('chat.files')
  const locale = useLocale()
  return (
    <div
      className={cn(
        'moldy-chat-card moldy-card-hover flex w-full flex-wrap items-center gap-2 px-3 py-3 text-sm',
        active && 'border-primary bg-accent',
      )}
    >
      <button
        ref={restoreFocus ? focusReturnedFile : undefined}
        type="button"
        className="flex min-w-0 grow basis-56 items-center gap-3 rounded-md text-left focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-hidden"
        onClick={() => onSelect(artifact)}
      >
        <span className="flex size-10 shrink-0 items-center justify-center rounded-md border border-border bg-muted text-muted-foreground">
          <FileIcon className="size-5" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="line-clamp-2 font-medium wrap-anywhere text-foreground">
            {artifact.display_name}
          </span>
          <span className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <Badge variant="secondary" className="shrink-0">
              {tFiles('generatedBadge')}
            </Badge>
            <span className="truncate">
              {artifact.extension?.toUpperCase() || t(`kinds.${artifact.artifact_kind}`)}
              {artifact.version_number ? ` · v${artifact.version_number}` : ''}
            </span>
            <Badge variant="outline">{formatDisplayBytes(artifact.size_bytes)}</Badge>
          </span>
          {position && (
            <span className="mt-1 flex flex-wrap gap-x-1.5 text-xs text-muted-foreground">
              <span>{t('sameNamePosition', position)}</span>
              <span>
                {formatDisplayDateTime(artifact.created_at, {
                  locale,
                  format: {
                    month: 'short',
                    day: 'numeric',
                    hour: '2-digit',
                    minute: '2-digit',
                    hourCycle: 'h23',
                  },
                })}
              </span>
            </span>
          )}
        </span>
      </button>
      <JumpToMessageButton
        className="ml-auto"
        messageId={artifact.linked_message_ids?.[0] ?? artifact.assistant_msg_id}
      />
    </div>
  )
}

function AttachedFileCard({ file, conversationId }: { file: FileItem; conversationId: string }) {
  const t = useTranslations('chat.rightRail.artifacts')
  const tFiles = useTranslations('chat.files')
  const tMessageArtifacts = useTranslations('chat.message.artifacts')
  const [open, setOpen] = useState(false)
  const isImage = file.mime_type.startsWith('image/')
  const downloadHref = resolveImageUrl(file.download_url) ?? file.download_url
  const brief: MessageAttachmentBrief = {
    id: file.id,
    filename: file.name,
    mime_type: file.mime_type,
    size_bytes: file.size_bytes ?? 0,
    url: file.preview_url,
  }
  return (
    <div className="moldy-chat-card moldy-card-hover flex w-full items-center gap-2 px-3 py-3 text-sm">
      <button
        type="button"
        className="flex min-w-0 flex-1 items-center gap-3 text-left focus-visible:outline-hidden"
        aria-label={tMessageArtifacts('openLabel', { name: file.name })}
        onClick={() => setOpen(true)}
      >
        <span className="flex size-10 shrink-0 items-center justify-center rounded-md border border-border bg-muted text-muted-foreground">
          {isImage ? <ImageIcon className="size-5" /> : <FileIcon className="size-5" />}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate font-medium text-foreground">{file.name}</span>
          <span className="mt-0.5 flex items-center gap-1.5 text-xs text-muted-foreground">
            <Badge variant="outline" className="shrink-0">
              {tFiles('attachedBadge')}
            </Badge>
            <span className="truncate">
              {file.extension?.toUpperCase() ?? formatDisplayBytes(file.size_bytes ?? 0)}
            </span>
          </span>
        </span>
      </button>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        className="shrink-0 text-muted-foreground"
        aria-label={t('download')}
        render={<a href={downloadHref} download={file.name} aria-label={t('download')} />}
      >
        <DownloadIcon className="size-4" />
      </Button>
      <JumpToMessageButton messageId={file.message_id} />
      <AttachmentPreviewDialog
        target={conversationId}
        brief={brief}
        open={open}
        onOpenChange={setOpen}
      />
    </div>
  )
}

export function ArtifactPanelContent({ payload }: Props) {
  const t = useTranslations('chat.rightRail.artifacts')
  const tFiles = useTranslations('chat.files')
  const common = useTranslations('common')
  const artifactsQuery = useConversationArtifacts(payload.conversationId)
  const filesQuery = useConversationFiles(payload.conversationId)
  const denied = useConversationFileDenial(payload.conversationId)
  const state = useAtomValue(chatArtifactsAtom)[payload.conversationId]
  const selectArtifact = useSetAtom(selectChatArtifactAtom)
  const setRightRail = useSetAtom(chatRightRailAtom)
  const openedMutation = useRecordArtifactOpened()
  const items = useMemo(() => state?.items ?? [], [state?.items])
  const namePositions = useMemo(() => repeatedNames(items), [items])
  const attachedFiles = useMemo(
    () => (filesQuery.data ?? []).filter((file) => file.source === 'attached'),
    [filesQuery.data],
  )
  const selected = useRailArtifact(payload)
  const view = payload.view ?? (payload.selectedArtifactId ? 'preview' : 'list')

  const handleSelect = (artifact: ArtifactSummary) => {
    selectArtifact({ conversationId: payload.conversationId, artifactId: artifact.id })
    openedMutation.mutate(artifact.id)
    setRightRail({
      mode: 'artifacts',
      artifacts: {
        conversationId: payload.conversationId,
        selectedArtifactId: artifact.id,
        view: 'preview',
      },
    })
  }

  const handleDownloadAll = () => {
    for (const artifact of items) {
      openExternalUrl(resolveImageUrl(artifact.download_url) ?? artifact.download_url)
    }
  }

  if (denied) return <ApiErrorState error={denied} />

  const loading = (
    <p role="status" className="text-sm text-muted-foreground">
      {t('loading')}
    </p>
  )
  const failed = artifactsQuery.isError || filesQuery.isError
  const pending = artifactsQuery.isLoading || filesQuery.isLoading
  const notice = failed ? (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-2 text-sm">
      <span>
        {artifactsQuery.isError && filesQuery.isError
          ? t('loadFailed')
          : artifactsQuery.isError
            ? t('generatedLoadFailed')
            : t('attachedLoadFailed')}
      </span>
      <Button
        size="sm"
        variant="outline"
        disabled={artifactsQuery.isRefetching || filesQuery.isRefetching}
        onClick={() => {
          if (artifactsQuery.isError) void artifactsQuery.refetch()
          if (filesQuery.isError) void filesQuery.refetch()
        }}
      >
        {common('retry')}
      </Button>
    </div>
  ) : pending ? (
    loading
  ) : null

  if (items.length === 0 && attachedFiles.length === 0) {
    if (notice) return notice
    return (
      <div className="moldy-muted-panel px-4 py-8 text-center text-sm text-muted-foreground">
        {t('emptyPanel')}
      </div>
    )
  }

  if (view === 'preview' && !selected && (artifactsQuery.isLoading || items.length > 0)) {
    return notice ?? loading
  }

  if (view === 'list' || !selected) {
    const totalCount = items.length + attachedFiles.length
    return (
      <div className="space-y-4">
        {notice}
        <div className="flex items-center justify-between gap-3">
          <h3 className="min-w-0 text-sm font-semibold text-foreground">
            {t('listDescription', { count: totalCount })}
          </h3>
          {items.length > 0 && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="shrink-0 gap-1.5"
              onClick={handleDownloadAll}
            >
              <DownloadIcon className="size-4" />
              {t('downloadAll')}
            </Button>
          )}
        </div>

        {items.length > 0 && (
          <section className="space-y-2">
            <h4 className="text-xs font-semibold text-muted-foreground">
              {tFiles('generatedSection')}
            </h4>
            <div className="space-y-2">
              {items.map((artifact) => (
                <GeneratedFileRow
                  key={artifact.id}
                  artifact={artifact}
                  position={namePositions.get(artifact.id)}
                  active={selected?.id === artifact.id}
                  restoreFocus={payload.selectedArtifactId === artifact.id}
                  onSelect={handleSelect}
                />
              ))}
            </div>
          </section>
        )}

        {attachedFiles.length > 0 && (
          <section className="space-y-2">
            <h4 className="text-xs font-semibold text-muted-foreground">
              {tFiles('attachedSection')}
            </h4>
            <div className="space-y-1">
              {attachedFiles.map((file) => (
                <AttachedFileCard
                  conversationId={payload.conversationId}
                  key={file.id}
                  file={file}
                />
              ))}
            </div>
          </section>
        )}
      </div>
    )
  }

  return (
    <section
      data-document-source={selected.id}
      data-document-chat={payload.conversationId}
      data-document-version={selected.version_id}
      data-document-number={selected.version_number}
      data-document-name={selected.display_name}
    >
      <ChatConversationContext.Provider value={payload.conversationId}>
        <DocumentPanel artifact={selected} target={payload.conversationId}>
          <ArtifactPreview artifact={selected} previewMode={payload.previewMode ?? 'preview'} />
        </DocumentPanel>
      </ChatConversationContext.Provider>
    </section>
  )
}
