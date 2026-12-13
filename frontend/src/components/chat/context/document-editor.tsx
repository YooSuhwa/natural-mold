'use client'
import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { useChatDocument } from '@/lib/hooks/use-chat-document'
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
  if (!refs.length && !failed) return null
  return (
    <div className="flex flex-wrap gap-1">
      {failed && <span role="alert">{t('loadError')}</span>}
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
                setPin={setPin}
                targetConversationId={conversationId}
                onSaved={(id, version) => {
                  update(opened, { kind: 'artifact', id, version_id: version, label: opened.label })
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
