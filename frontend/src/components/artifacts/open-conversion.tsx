'use client'

import { useSetAtom } from 'jotai'
import { useTranslations } from 'next-intl'
import { Button, buttonVariants } from '@/components/ui/button'
import { useWorkingDocument } from '@/lib/hooks/use-working-document'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import { resolveImageUrl } from '@/lib/utils'
import { useChatConversationId } from '@/components/chat/conversation-context'
import { useConversationArtifacts } from '@/lib/hooks/use-conversation-artifacts'
import { useRecordArtifactOpened } from '@/lib/hooks/use-artifact-library'
import { selectChatArtifactAtom } from '@/lib/stores/chat-artifacts'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'

export function OpenConversion({
  cid,
  id,
  version,
  original = false,
  close,
}: {
  cid: string
  id: string
  version: string
  original?: boolean
  close?: () => void
}) {
  const active = useChatConversationId()
  const items = useConversationArtifacts(active === cid ? cid : null)
  const select = useSetAtom(selectChatArtifactAtom)
  const rail = useSetAtom(chatRightRailAtom)
  const opened = useRecordArtifactOpened()
  const t = useTranslations('chat.documentRevision')
  const work = useWorkingDocument(active === cid && !original ? cid : '')
  const capabilities = useDocumentCapabilities(active === cid).data
  const item = items.data?.find((item) => item.id === id && item.version_id === version)
  if (active !== cid || !item) return null
  const ext = item.extension?.toLowerCase() ?? ''
  const bindable =
    !original &&
    item.size_bytes <= 4 * 1024 ** 2 &&
    (ext === 'md' ||
      (capabilities?.read_v2 &&
        capabilities.conversions?.[ext]?.length &&
        (ext === 'pdf' || capabilities.formats[ext])))
  const show = () => {
    select({ conversationId: cid, artifactId: id })
    rail({
      mode: 'artifacts',
      artifacts: { conversationId: cid, selectedArtifactId: id, view: 'preview' },
    })
    opened.mutate(id)
    close?.()
  }
  return (
    <>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={!!bindable && (!work.loaded || work.action.isPending || !!work.doc?.proposal)}
        onClick={() => {
          if (!bindable) show()
          else work.action.mutate({ id, version_id: version }, { onSuccess: show })
        }}
      >
        {t(original ? 'openConversionSource' : bindable ? 'openConversion' : 'previewConversion')}
      </Button>
      {!original && (
        <a
          className={buttonVariants({ variant: 'ghost', size: 'sm' })}
          href={resolveImageUrl(item.download_url) ?? item.download_url}
          download={item.display_name}
        >
          {t('downloadConversion')}
        </a>
      )}
      {work.action.isError && <span role="alert">{t('conflict')}</span>}
    </>
  )
}
