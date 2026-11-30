'use client'

import { DownloadIcon, FileJsonIcon, FileTextIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { DialogShell } from '@/components/shared/dialog-shell'
import { Button } from '@/components/ui/button'
import {
  conversationToJson,
  conversationToMarkdown,
  downloadTextFile,
  exportFilename,
  type ExportLabels,
} from '@/lib/chat/conversation-export'
import { isExportWaiting, useExportMessages } from '@/lib/hooks/use-conversations'

interface ExportDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  conversationId: string
}

export function ExportDialog({ open, onOpenChange, conversationId }: ExportDialogProps) {
  const t = useTranslations('conversationExport')
  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="md" height="auto">
      <DialogShell.Header
        icon={<DownloadIcon className="size-5" />}
        title={t('title')}
        description={t('description')}
      />
      {/* Body is inert when closed (DialogPortal unmounts), so it can fetch freely. */}
      {open ? (
        <ExportDialogBody conversationId={conversationId} onDone={() => onOpenChange(false)} />
      ) : null}
    </DialogShell>
  )
}

function fileTimestamp(): string {
  // ISO를 파일명 안전한 형태로 (콜론/점 제거). "2026-07-02T00-30-00".
  return new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
}

function ExportDialogBody({
  conversationId,
  onDone,
}: {
  conversationId: string
  onDone: () => void
}) {
  const t = useTranslations('conversationExport')
  const {
    data: envelope,
    isLoading,
    isError,
    error,
    isFetching,
    refetch,
  } = useExportMessages(conversationId)

  const tSteer = useTranslations('chat.runSteer')
  const labels: ExportLabels = {
    roleUser: t('role.user'),
    steer: tSteer('bubbleLabel'),
    roleAssistant: t('role.assistant'),
    roleTool: t('role.tool'),
    toolCalls: t('toolCalls'),
    attachments: t('attachments'),
    exportedAt: t('exportedAt'),
  }

  const waiting = isExportWaiting(error)
  const messageCount = envelope?.messages.length ?? 0
  const disabled = isFetching || !envelope || messageCount === 0

  async function download(format: 'md' | 'json') {
    // Recheck ownership, the selected branch and its policy decisions at click time.
    const result = await refetch()
    if (result.isError || !result.data?.messages.length) {
      if (!isExportWaiting(result.error)) toast.error(t('error'))
      return
    }
    const latest = result.data
    const markdown = format === 'md'
    const content = markdown
      ? conversationToMarkdown(latest.messages, {
          title: latest.export_title?.trim() || conversationId,
          exportedAt: new Date().toISOString(),
          labels,
        })
      : conversationToJson(latest)
    downloadTextFile(
      content,
      exportFilename(conversationId, format, fileTimestamp()),
      markdown ? 'text/markdown' : 'application/json',
    )
    toast.success(t('toast.exported'))
    onDone()
  }

  return (
    <DialogShell.Body>
      {isLoading ? (
        <p className="text-sm text-muted-foreground">{t('loading')}</p>
      ) : waiting ? (
        <p className="text-sm text-muted-foreground">{t('waiting')}</p>
      ) : isError ? (
        <p className="text-sm text-status-danger">{t('error')}</p>
      ) : messageCount === 0 ? (
        <p className="text-sm text-muted-foreground">{t('empty')}</p>
      ) : (
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">{t('hint', { count: messageCount })}</p>
          <div className="flex flex-col gap-2">
            <Button
              variant="outline"
              onClick={() => void download('md')}
              disabled={disabled}
              className="justify-start"
            >
              <FileTextIcon className="size-4" />
              {t('formatMarkdown')}
            </Button>
            <Button
              variant="outline"
              onClick={() => void download('json')}
              disabled={disabled}
              className="justify-start"
            >
              <FileJsonIcon className="size-4" />
              {t('formatJson')}
            </Button>
          </div>
        </div>
      )}
    </DialogShell.Body>
  )
}
