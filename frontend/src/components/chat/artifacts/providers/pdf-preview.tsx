import { useEffect, useRef } from 'react'
import { usePdfPreview } from '@/lib/hooks/use-pdf-preview'
import { DocumentPreviewShell } from './document-preview-shell'
import { useTranslations } from 'next-intl'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'

export function PdfReview({
  data,
  name,
  fullSize = false,
}: {
  data: ArrayBuffer | Blob
  name: string
  fullSize?: boolean
}) {
  const ref = useRef<HTMLIFrameElement>(null)
  const t = useTranslations('chat.rightRail.artifacts')
  useEffect(() => {
    const frame = ref.current
    if (!frame) return
    const url = URL.createObjectURL(
      data instanceof Blob && data.type === 'application/pdf'
        ? data
        : new Blob([data], { type: 'application/pdf' }),
    )
    frame.src = url
    return () => {
      frame.removeAttribute('src')
      URL.revokeObjectURL(url)
    }
  }, [data])
  return (
    <iframe
      ref={ref}
      title={t('pdfPreviewTitle', { name })}
      className={
        fullSize
          ? 'h-[520px] w-full border border-border bg-background'
          : 'h-96 w-full border border-border bg-background'
      }
    />
  )
}

function PdfPreview({ artifact }: ArtifactPreviewProps) {
  const pdf = usePdfPreview(artifact)
  return (
    <DocumentPreviewShell
      artifact={artifact}
      title={artifact.display_name}
      isLoading={pdf.isFetching}
      error={pdf.isError ? 'PDF_UNAVAILABLE' : null}
    >
      {pdf.data && !pdf.isFetching && !pdf.isError ? (
        <PdfReview fullSize data={pdf.data} name={artifact.display_name} />
      ) : null}
    </DocumentPreviewShell>
  )
}

export const PdfPreviewProvider: ArtifactPreviewProvider = {
  id: 'pdf',
  priority: 90,
  requiresText: false,
  kinds: ['pdf'],
  extensions: ['pdf'],
  mimeTypes: ['application/pdf'],
  match: (artifact) => artifact.artifact_kind === 'pdf' || artifact.mime_type === 'application/pdf',
  render: (props) => <PdfPreview {...props} />,
}
