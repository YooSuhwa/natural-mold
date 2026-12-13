import { useEffect, useRef } from 'react'
import { useTranslations } from 'next-intl'
import { resolveImageUrl } from '@/lib/utils'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'

export function PdfReview({ data, name }: { data: ArrayBuffer; name: string }) {
  const ref = useRef<HTMLIFrameElement>(null)
  const t = useTranslations('chat.rightRail.artifacts')
  useEffect(() => {
    const frame = ref.current
    if (!frame) return
    const url = URL.createObjectURL(new Blob([data], { type: 'application/pdf' }))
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
      className="h-96 w-full border border-border bg-background"
    />
  )
}

function PdfPreview({ artifact }: ArtifactPreviewProps) {
  const t = useTranslations('chat.rightRail.artifacts')
  return (
    <iframe
      src={resolveImageUrl(artifact.preview_url) ?? ''}
      title={t('pdfPreviewTitle', { name: artifact.display_name })}
      className="h-[520px] w-full border border-border bg-background"
    />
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
