'use client'
import { createContext, useContext, useState } from 'react'
import { useTranslations } from 'next-intl'
import { resolveImageUrl } from '@/lib/utils'
import { useDocumentEvidence } from '@/lib/hooks/use-document-status'

export const EvidenceConversation = createContext<string | null>(null)

export function EvidenceLinks({
  evidence,
  marker,
}: {
  evidence: Pick<ReturnType<typeof useDocumentEvidence>, 'data'>
  marker?: string
}) {
  const tDocuments = useTranslations('chat.documentJobs')
  const items = marker
    ? evidence.data?.items.filter(
        (source) => source.cited && source.url && source.marker === marker,
      )
    : evidence.data?.items
  if (marker && !items?.length) return <span role="alert">{tDocuments('missingCitation')}</span>
  return (
    <>
      {items?.some((item) => item.omitted_reason === 'budget') && (
        <span className="mr-2">{tDocuments('budget')}</span>
      )}
      {items?.map((source) =>
        source.omitted_reason === 'budget' ? null : source.url ? (
          <div key={source.citation_id}>
            <a
              className={
                marker
                  ? 'font-medium text-primary-strong-text underline underline-offset-2'
                  : 'mr-2 underline'
              }
              href={resolveImageUrl(source.url) ?? undefined}
              target="_blank"
              rel="noopener noreferrer"
            >
              {!marker && source.cited ? tDocuments('cited') + ' ' : null}
              {source.label}
              {source.version_number ? ' v' + source.version_number : null}{' '}
              {source.locator ? tDocuments('page', { page: source.locator }) : null}{' '}
              {source.partial ? tDocuments('partial') : null}
            </a>
            {source.ocr?.length ? (
              <details className="my-1 max-w-sm rounded-lg border border-border px-3 py-2">
                <summary className="cursor-pointer font-medium">{tDocuments('ocrReview')}</summary>
                <p className="mt-2">{tDocuments('ocrReviewHint')}</p>
                <ul className="mt-1 max-h-48 overflow-y-auto">
                  {source.ocr.map((box) => (
                    <li
                      key={[box.figure, box.page, box.row].join('-')}
                      className="flex items-center gap-2 py-1"
                    >
                      <span
                        aria-hidden="true"
                        className="relative size-7 shrink-0 overflow-hidden rounded-sm border border-border"
                      >
                        <span
                          className="absolute min-h-px min-w-px bg-current"
                          style={{
                            left: box.x + '%',
                            top: box.y + '%',
                            width: box.w + '%',
                            height: box.h + '%',
                          }}
                        />
                      </span>
                      <span>
                        {box.figure
                          ? tDocuments('ocrFigure', { number: box.figure })
                          : tDocuments('page', { page: box.page })}
                        {' · '}
                        {tDocuments('ocrPosition', {
                          row: box.row,
                          y: box.y,
                          confidence: box.confidence,
                        })}
                        {box.confidence < 85 && (
                          <strong className="ml-1">{tDocuments('ocrCheck')}</strong>
                        )}
                      </span>
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
          </div>
        ) : (
          <span key={source.citation_id}>{tDocuments('unavailable')}</span>
        ),
      )}
      {!marker && evidence.data?.unverified_citation && (
        <span role="alert">{tDocuments('unverified')}</span>
      )}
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
        ) : evidence.data?.items.length || evidence.data?.unverified_citation ? (
          <EvidenceLinks evidence={evidence} />
        ) : (
          t('noSources')
        ))}
    </details>
  )
}
