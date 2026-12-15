'use client'

import { useTranslations } from 'next-intl'
import type { useDocumentStatus } from '@/lib/hooks/use-document-status'
import { EvidenceLinks } from './document-evidence'

type DocumentStatus = ReturnType<typeof useDocumentStatus>
type NoticeProps = {
  jobs: Pick<DocumentStatus['jobs'], 'data'>
  evidence: Pick<DocumentStatus['evidence'], 'data'>
  active: boolean
}

export function DocumentStatusNotice({ jobs, evidence, active }: NoticeProps) {
  const tDocuments = useTranslations('chat.documentJobs')
  const successful = new Set<string>()
  const visibleJobs = jobs.data?.items.filter((job) => {
    if (job.status !== 'ready' || job.missing_pages?.length || job.retry_reference) return true
    if (!active) return false
    if (!job.filename) return true
    if (successful.has(job.filename)) return false
    successful.add(job.filename)
    return true
  })
  const data = active ? undefined : evidence.data
  const items =
    data?.items.filter(
      (source) =>
        !source.version_number ||
        !source.url ||
        source.omitted_reason ||
        source.partial ||
        source.ocr?.some((box) => box.confidence < 85),
    ) ?? []
  return visibleJobs?.length || items.length || data?.unverified_citation ? (
    <div role="status" className="text-xs text-muted-foreground">
      {data && (items.length > 0 || data.unverified_citation) && (
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span>{tDocuments('previousAnswer')}</span>
          <EvidenceLinks evidence={{ data: { ...data, items } }} />
        </div>
      )}
      {visibleJobs?.map((job, index) => (
        <span className="mr-2" key={job.job_id ?? index}>
          {job.filename ? job.filename + ' · ' : null}
          {tDocuments(job.status)}
          {job.missing_pages?.length
            ? tDocuments('missingPages', { pages: job.missing_pages.join(', ') })
            : null}
        </span>
      ))}
    </div>
  ) : null
}
