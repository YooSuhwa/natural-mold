'use client'
import { useQuery } from '@tanstack/react-query'
import { AttachmentPreviewDialog } from '@/components/chat/message-attachments'
import { apiFetch } from '@/lib/api/client'
import type { MessageAttachmentBrief } from '@/lib/types'
import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { useChatDocument, versionLabel } from '@/lib/hooks/use-chat-document'
import { DocumentRevisions } from '@/components/artifacts/document-revisions'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'

type DocumentRef = Extract<ResourceContextReference, { kind: 'artifact' }>
type Props = {
  conversationId: string
  selected: readonly ResourceContextReference[]
  add: (ref: ResourceContextReference) => void
  update: (old: ResourceContextReference, next: ResourceContextReference) => void
}

export function DocumentEditor({ conversationId, selected, add, update }: Props) {
  const t = useTranslations('chat.documentRevision')
  const [opened, setOpened] = useState<DocumentRef | null>(null)
  const [pin, setPin] = useState('')
  const { failed, versions } = useChatDocument(conversationId, add, opened)
  const refs = selected.filter((r): r is DocumentRef => r.kind === 'artifact')
  const files = selected.filter((r) => r.kind === 'file')
  const [file, setFile] = useState('')
  const meta = useQuery({
    queryKey: ['upload-content', file, 'metadata'],
    enabled: !!file && files.some((f) => f.id === file),
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) =>
      apiFetch<MessageAttachmentBrief>('/api/uploads/' + file + '/metadata', { signal }),
  })
  if (!refs.length && !files.length && !failed) return null
  return (
    <div className="flex flex-wrap gap-1">
      {files.map((ref) => (
        <Button
          key={ref.id}
          type="button"
          size="sm"
          variant="ghost"
          className="max-w-full"
          onClick={() => {
            if (file === ref.id) void meta.refetch()
            else setFile(ref.id)
          }}
        >
          <span className="truncate">
            {t('openDocument', { label: ref.label ?? t('version') })}
          </span>
        </Button>
      ))}
      {meta.data && files.some((f) => f.id === file) && !meta.isError && (
        <AttachmentPreviewDialog
          open
          target={conversationId}
          brief={meta.data}
          onOpenChange={(open) => {
            if (!open) setFile('')
          }}
        />
      )}
      {(failed || meta.isError) && <span role="alert">{t('loadError')}</span>}
      {refs.map((ref) => (
        <Button
          type="button"
          key={ref.id + ref.version_id}
          variant="ghost"
          size="sm"
          className="max-w-full"
          onClick={() => {
            setPin(ref.version_id ?? '')
            setOpened(ref)
          }}
        >
          <span className="truncate">
            {t('openDocument', { label: ref.label ?? t('version') })}
          </span>
        </Button>
      ))}
      {opened && (
        <DialogShell
          open
          size="xl"
          height="tall"
          onOpenChange={(open) => {
            if (!open) setOpened(null)
          }}
        >
          <DialogShell.Header
            title={opened.label ?? t('version')}
            description={versions.data?.revisions_enabled ? t('saveHere') : t('version')}
          />
          <DialogShell.Body>
            {versions.isError ? (
              <p role="alert">{t('loadError')}</p>
            ) : versions.data?.current ? (
              <DocumentRevisions
                current={versions.data.current}
                pin={pin}
                unavailableVersions={refs.flatMap((r) =>
                  r.id === opened.id && r.version_id && r.version_id !== opened.version_id
                    ? [r.version_id]
                    : [],
                )}
                setPin={(id) => {
                  setPin(id)
                  const item = versions.data?.items.find((v) => v.version_id === id)
                  if (!item) return
                  const next: DocumentRef = {
                    kind: 'artifact',
                    id: opened.id,
                    version_id: id,
                    label: versionLabel(item.original_filename, item.version_number),
                  }
                  update(opened, next)
                  setOpened(next)
                }}
                targetConversationId={conversationId}
                onSaved={(id, version, number) => {
                  update(opened, {
                    kind: 'artifact',
                    id,
                    version_id: version,
                    label: versionLabel(
                      versions.data?.current.display_name ?? opened.label ?? t('version'),
                      number,
                    ),
                  })
                  setOpened(null)
                }}
              />
            ) : null}
          </DialogShell.Body>
        </DialogShell>
      )}
    </div>
  )
}
