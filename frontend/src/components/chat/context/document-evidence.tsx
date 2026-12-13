'use client'
import { createContext, useContext, useState } from 'react'
import { useTranslations } from 'next-intl'
import { resolveImageUrl } from '@/lib/utils'
import { useDocumentEvidence } from '@/lib/hooks/use-document-status'

export const EvidenceConversation = createContext<string | null>(null)

export function EvidenceLinks({ evidence }: { evidence: ReturnType<typeof useDocumentEvidence> }) {
  const tDocuments = useTranslations('chat.documentJobs')
  return (
    <>
      {evidence.data?.items.map((source) =>
        source.url ? (
          <a
            className="mr-2 underline"
            key={source.citation_id}
            href={resolveImageUrl(source.url) ?? undefined}
            target="_blank"
            rel="noopener noreferrer"
          >
            {source.cited ? tDocuments('cited') + ' ' : null}
            {source.label} {source.locator ? tDocuments('page', { page: source.locator }) : null}{' '}
            {source.partial ? tDocuments('partial') : null}
          </a>
        ) : (
          <span key={source.citation_id}>{tDocuments('unavailable')}</span>
        ),
      )}
      {evidence.data?.unverified_citation && <span role="alert">{tDocuments('unverified')}</span>}
    </>
  )
}

export function MessageEvidence({ messageId }: { messageId?: string }) {
  const conversation = useContext(EvidenceConversation)
  const [opened, setOpened] = useState(false)
  const t = useTranslations('chat.documentJobs')
  const evidence = useDocumentEvidence(conversation ?? '', messageId, !!conversation && opened)
  if (!conversation || !messageId) return null
  return (
    <details
      className="mt-1 text-xs text-muted-foreground"
      onToggle={(e) => setOpened(e.currentTarget.open)}
    >
      <summary className="cursor-pointer">{t('answerSources')}</summary>
      {opened &&
        (evidence.isFetching ? (
          t('loadingSources')
        ) : evidence.isError ? (
          t('unavailable')
        ) : evidence.data?.items.length ? (
          <EvidenceLinks evidence={evidence} />
        ) : (
          t('noSources')
        ))}
    </details>
  )
}
