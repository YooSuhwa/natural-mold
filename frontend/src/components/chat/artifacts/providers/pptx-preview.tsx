import { ChevronLeftIcon, ChevronRightIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'
import { DocumentPreviewShell } from './document-preview-shell'
import { usePptxViewer } from '@/lib/hooks/use-pptx-viewer'
import { useArtifactArrayBuffer } from './use-artifact-binary'

export function PptxPreview({ artifact }: ArtifactPreviewProps) {
  const t = useTranslations('chat.rightRail.artifacts.documentPreview')
  const binary = useArtifactArrayBuffer(artifact)
  const {
    isolated,
    canvasRef,
    frameRef,
    slideIndex,
    slideCount,
    isRendering,
    goToSlide,
    renderError,
  } = usePptxViewer(binary.data)
  const error = binary.error instanceof Error ? binary.error.message : renderError

  return (
    <DocumentPreviewShell
      artifact={artifact}
      title={artifact.display_name}
      isLoading={binary.isLoading}
      error={error}
      toolbar={
        slideCount > 0 && (
          <>
            <Button
              variant="ghost"
              size="icon-xs"
              onClick={() => void goToSlide(slideIndex - 1)}
              disabled={slideIndex <= 0 || isRendering}
              aria-label={t('previousPage')}
            >
              <ChevronLeftIcon className="size-3.5" />
            </Button>
            <span className="min-w-16 text-center text-xs text-muted-foreground">
              {t('page', { current: slideIndex + 1, total: slideCount })}
            </span>
            <Button
              variant="ghost"
              size="icon-xs"
              onClick={() => void goToSlide(slideIndex + 1)}
              disabled={slideIndex >= slideCount - 1 || isRendering}
              aria-label={t('nextPage')}
            >
              <ChevronRightIcon className="size-3.5" />
            </Button>
          </>
        )
      }
    >
      <div className="bg-background p-3">
        {isolated && (
          <iframe
            ref={frameRef}
            title={artifact.display_name}
            tabIndex={-1}
            aria-hidden="true"
            className="sr-only"
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
          />
        )}
        <div className="mx-auto w-full overflow-hidden border border-border bg-paper">
          <canvas
            ref={canvasRef}
            role="img"
            aria-label={artifact.display_name}
            data-testid="pptx-preview-canvas"
            data-renderer={isolated ? 'isolated' : 'builtin'}
            width={1280}
            height={720}
            className="block h-auto w-full"
          />
        </div>
      </div>
    </DocumentPreviewShell>
  )
}

export const PptxPreviewProvider: ArtifactPreviewProvider = {
  id: 'pptx',
  priority: 86,
  requiresText: false,
  extensions: ['pptx'],
  mimeTypes: ['application/vnd.openxmlformats-officedocument.presentationml.presentation'],
  render: (props) => <PptxPreview {...props} />,
}
