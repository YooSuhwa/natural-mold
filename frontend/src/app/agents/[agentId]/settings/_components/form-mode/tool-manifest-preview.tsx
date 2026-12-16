'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { useApiErrorMessage } from '@/components/shared/api-error-state'
import { Button } from '@/components/ui/button'
import { ApiError, mapApiErrorToUiState } from '@/lib/api/client'
import { useToolManifestPreview } from '@/lib/hooks/use-agents'

function failureKind(error: unknown): 'forbidden' | 'notFound' | 'retry' | 'other' {
  const { kind, retryable } = mapApiErrorToUiState(error)
  if (kind === 'permission_required') return 'forbidden'
  if (kind === 'not_found') return 'notFound'
  if (kind === 'unknown' && error instanceof ApiError) {
    if (error.status === 403) return 'forbidden'
    if (error.status === 404) return 'notFound'
  }
  return retryable ? 'retry' : 'other'
}

interface ToolManifestPreviewBoxProps {
  agentId: string
}

export function ToolManifestPreviewBox({ agentId }: ToolManifestPreviewBoxProps) {
  const t = useTranslations('agent.settings.toolManifestPreview')
  const tApiError = useTranslations('common.apiError')
  const errorMessage = useApiErrorMessage()
  const [open, setOpen] = useState(false)
  const preview = useToolManifestPreview(agentId, open)
  const failure = preview.isError ? failureKind(preview.error) : null

  return (
    <details
      className="moldy-muted-panel"
      data-testid="tool-manifest-preview"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="cursor-pointer px-3 py-2 text-xs font-medium pointer-coarse:py-3.5">
        {t('title')}
      </summary>
      <div className="flex flex-col gap-1.5 px-3 pb-3">
        <p className="text-xs text-muted-foreground break-keep text-pretty">{t('description')}</p>
        {preview.isPending ? (
          <p role="status" className="text-xs text-muted-foreground break-keep text-pretty">
            {t('loading')}
          </p>
        ) : failure === 'forbidden' || failure === 'notFound' ? (
          <p role="alert" className="text-xs text-muted-foreground break-keep text-pretty">
            {t(failure)}
          </p>
        ) : failure === 'other' ? (
          <p role="alert" className="text-xs text-muted-foreground break-keep text-pretty">
            {errorMessage(preview.error, t('error'))}
          </p>
        ) : preview.isError ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p role="alert" className="text-xs text-muted-foreground break-keep text-pretty">
              {t('error')}
            </p>
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="pointer-coarse:min-h-11"
              disabled={preview.isFetching}
              onClick={() => void preview.refetch()}
            >
              {tApiError('retry')}
            </Button>
          </div>
        ) : preview.data.prompt ? (
          <pre
            data-testid="tool-manifest-preview-prompt"
            className="max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-xs"
          >
            {preview.data.prompt}
          </pre>
        ) : (
          <p className="text-xs text-muted-foreground break-keep text-pretty">{t('empty')}</p>
        )}
      </div>
    </details>
  )
}
