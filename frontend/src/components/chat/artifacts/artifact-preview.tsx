'use client'

import { useScopedPreview } from '@/lib/hooks/use-preview-page'
import { useDocumentCopy } from '@/lib/hooks/use-document-copy'
import { Button } from '@/components/ui/button'
import { documentKeys } from '@/lib/api/document-keys'
import { readDocumentSource } from '@/lib/api/document-source'
import { useQuery } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { artifactKeys, getArtifactTextContent } from '@/lib/api/artifacts'
import type { ArtifactSummary, ArtifactTextContent } from '@/lib/types'
import { DocumentPreviewShell } from './providers/document-preview-shell'
import { ArtifactCodeBlock } from './artifact-code-block'
import { getArtifactPreviewProvider } from './preview-registry'
import { canShowArtifactSource } from './source-capabilities'

interface ArtifactPreviewProps {
  artifact: ArtifactSummary | null
  previewMode?: 'preview' | 'code'
  textLoader?: (() => Promise<ArtifactTextContent>) | null
}

export function ArtifactPreview({
  artifact,
  previewMode = 'preview',
  textLoader,
}: ArtifactPreviewProps) {
  const t = useTranslations('chat.rightRail.artifacts')
  const scoped = useScopedPreview()
  const provider = artifact ? getArtifactPreviewProvider(artifact) : null
  const shouldLoadText = Boolean(
    artifact &&
    (provider?.requiresText || (previewMode === 'code' && canShowArtifactSource(artifact))),
  )
  const textQuery = useQuery({
    queryKey: textLoader
      ? ['upload-content', artifact?.id ?? '']
      : artifactKeys.content(artifact?.id, artifact?.version_id),
    queryFn: () =>
      textLoader ? textLoader() : getArtifactTextContent(artifact?.id ?? '', artifact?.version_id),
    enabled: shouldLoadText,
    staleTime: 30_000,
  })

  if (!artifact || !provider) {
    return (
      <div className="moldy-muted-panel px-4 py-8 text-center text-sm text-muted-foreground">
        {t('emptySelection')}
      </div>
    )
  }

  if (textQuery.isError) {
    return <ApiErrorState error={textQuery.error} onRetry={() => void textQuery.refetch()} />
  }

  if (previewMode === 'code' && !canShowArtifactSource(artifact)) {
    return (
      <div className="moldy-muted-panel px-4 py-8 text-center text-sm text-muted-foreground">
        {t('sourceUnavailable')}
      </div>
    )
  }

  const renderContent = (data: ArtifactTextContent | null) => {
    if (previewMode === 'code') {
      if (textQuery.isLoading)
        return <div className="text-sm text-muted-foreground">{t('loading')}</div>
      return (
        <div className="moldy-muted-panel max-h-96 overflow-auto p-3">
          <ArtifactCodeBlock text={data?.text ?? ''} extension={artifact.extension} />
        </div>
      )
    }
    const content = provider.render({
      artifact,
      textContent: data,
      isLoadingText: textQuery.isLoading,
      largeText: textQuery.data?.truncated,
    })
    if (!['markdown', 'html'].includes(provider.id)) return content
    return (
      <DocumentPreviewShell
        artifact={artifact}
        title={artifact.display_name}
        isLoading={textQuery.isLoading}
      >
        {content}
      </DocumentPreviewShell>
    )
  }

  const previewKey = JSON.stringify([
    !!textLoader,
    artifact.id,
    scoped && !textLoader && (provider.id === 'xlsx' || provider.id === 'hwp-hwpx')
      ? provider.id
      : (artifact.version_id ?? artifact.sha256),
  ])
  if (textQuery.data?.truncated) {
    return (
      <PartialPreview
        key={previewKey}
        artifact={artifact}
        upload={!!textLoader}
        preview={textQuery.data}
        renderContent={renderContent}
      />
    )
  }
  return (
    <div key={previewKey} className="space-y-3">
      {renderContent(textQuery.data ?? null)}
    </div>
  )
}

function PartialPreview({
  artifact,
  upload,
  preview,
  renderContent,
}: {
  artifact: ArtifactSummary
  upload: boolean
  preview: ArtifactTextContent
  renderContent: (data: ArtifactTextContent) => React.ReactNode
}) {
  const t = useTranslations('chat.rightRail.artifacts')
  const source = { ...artifact, size_bytes: preview.size_bytes }
  const full = useQuery({
    queryKey: documentKeys.source(artifact.id, artifact.version_id, upload),
    queryFn: ({ signal }) => readDocumentSource(source, upload, signal),
    enabled: false,
    retry: false,
    gcTime: 0,
  })
  const { copy, copying } = useDocumentCopy(source, upload)
  const canRead = canShowArtifactSource(artifact)
  const expanded = full.data !== undefined
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-muted/40 p-2 text-xs">
        {!expanded && (
          <span className="mr-auto" role="status">
            {t('truncated')}
          </span>
        )}
        {full.isError && <span role="alert">{t('fullFailed')}</span>}
        {canRead && !expanded && (
          <Button
            size="sm"
            variant="outline"
            disabled={full.isFetching}
            onClick={() => void full.refetch()}
          >
            {full.isFetching ? t('loadingFull') : full.isError ? t('retryFull') : t('showFull')}
          </Button>
        )}
        {canRead && (
          <Button size="sm" variant="ghost" disabled={copying} onClick={() => void copy()}>
            {t('copyFull')}
          </Button>
        )}
      </div>
      {renderContent(expanded ? { ...preview, text: full.data, truncated: false } : preview)}
    </div>
  )
}
