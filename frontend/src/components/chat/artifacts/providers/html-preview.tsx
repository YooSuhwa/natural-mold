import { useMemo, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { safeHtml } from '@/lib/chat/safe-html'
import { useDocumentImages } from '@/lib/hooks/use-document-images'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'

function HtmlPreview({ artifact, textContent, isLoadingText }: ArtifactPreviewProps) {
  const t = useTranslations('chat.rightRail.artifacts')
  const [interactive, setInteractive] = useState(false)
  const source = textContent?.text ?? ''
  const resources = useDocumentImages(artifact, /<img\b/i.test(source))
  const result = useMemo(() => {
    try {
      return safeHtml(source, interactive, resources.images)
    } catch {
      return null
    }
  }, [source, interactive, resources.images])
  if (isLoadingText || resources.loading)
    return <div className="text-sm text-muted-foreground">{t('loading')}</div>
  if (!result || resources.failed) return <p role="alert">{t('fullFailed')}</p>
  return (
    <div className="space-y-2">
      {result.missing > 0 && (
        <p className="text-sm text-muted-foreground">
          {t('missingImages', { count: result.missing })}
        </p>
      )}
      {result.controls > 0 && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          aria-pressed={interactive}
          onClick={() => setInteractive(!interactive)}
        >
          {t(interactive ? 'staticMode' : 'interactiveMode')}
        </Button>
      )}
      <iframe
        key={interactive ? 'interactive' : 'static'}
        sandbox={interactive ? 'allow-scripts' : ''}
        srcDoc={result.html}
        referrerPolicy="no-referrer"
        title={t('htmlPreviewTitle', { name: artifact.display_name })}
        className="h-[520px] w-full border border-border bg-background"
      />
    </div>
  )
}

export const HtmlPreviewProvider: ArtifactPreviewProvider = {
  id: 'html',
  priority: 85,
  requiresText: true,
  kinds: ['html'],
  extensions: ['html', 'htm'],
  mimeTypes: ['text/html'],
  match: (artifact) => artifact.artifact_kind === 'html' || artifact.mime_type === 'text/html',
  render: (props) => <HtmlPreview key={props.artifact.id + props.artifact.version_id} {...props} />,
}
