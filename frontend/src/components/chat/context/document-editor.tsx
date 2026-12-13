'use client'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from '@/components/ui/dialog'
import { listArtifactVersions } from '@/lib/api/artifacts'
import { documentKeys } from '@/lib/api/document-keys'
import { DocumentRevisions } from '@/components/artifacts/document-revisions'
import {
  resourceContextReferenceSchema,
  type ResourceContextReference,
} from '@/lib/chat/context/resource-context'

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
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const key = 'document:' + conversationId
    const value = sessionStorage.getItem(key)
    if (!value) return
    const controller = new AbortController()
    async function restore(json: string) {
      const ref = resourceContextReferenceSchema.parse(JSON.parse(json))
      if (ref.kind !== 'artifact' || !ref.version_id) throw new Error()
      const data = await listArtifactVersions(ref.id, controller.signal)
      const item = data.items.find((v) => v.version_id === ref.version_id)
      if (!item || !data.read_enabled) throw new Error()
      if (controller.signal.aborted) return
      sessionStorage.removeItem(key)
      add({ ...ref, label: item.original_filename.slice(0, 255) })
    }
    void restore(value).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [conversationId, add])
  const versions = useQuery({
    queryKey: documentKeys.versions(opened?.id ?? '', opened?.version_id ?? null, 'editor'),
    enabled: !!opened,
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) => listArtifactVersions(opened?.id ?? '', signal),
  })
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
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open) setOpened(null)
          }}
        >
          <DialogContent className="max-h-[85dvh] grid-cols-1 overflow-y-auto sm:max-w-4xl">
            <DialogHeader>
              <DialogTitle>{opened.label ?? t('version')}</DialogTitle>
              <DialogDescription>
                {versions.data?.revisions_enabled ? t('saveHere') : t('version')}
              </DialogDescription>
            </DialogHeader>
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
          </DialogContent>
        </Dialog>
      )}
    </div>
  )
}
