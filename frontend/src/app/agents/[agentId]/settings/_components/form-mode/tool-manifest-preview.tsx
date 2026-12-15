'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { useToolManifestPreview } from '@/lib/hooks/use-agents'

interface ToolManifestPreviewBoxProps {
  agentId: string
}

export function ToolManifestPreviewBox({ agentId }: ToolManifestPreviewBoxProps) {
  const t = useTranslations('agent.settings.toolManifestPreview')
  const tApiError = useTranslations('common.apiError')
  const [open, setOpen] = useState(false)
  const preview = useToolManifestPreview(agentId, open)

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
