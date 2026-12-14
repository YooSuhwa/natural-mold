'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { useToolManifestPreview } from '@/lib/hooks/use-agents'

interface ToolManifestPreviewBoxProps {
  agentId: string
}

export function ToolManifestPreviewBox({ agentId }: ToolManifestPreviewBoxProps) {
  const t = useTranslations('agent.settings.toolManifestPreview')
  const [open, setOpen] = useState(false)
  const preview = useToolManifestPreview(agentId, open)

  return (
    <details
      className="rounded-md border bg-muted/30 px-2.5 py-2"
      data-testid="tool-manifest-preview"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="cursor-pointer text-xs font-medium">{t('title')}</summary>
      <div className="mt-2 flex flex-col gap-1.5">
        <p className="text-xs text-muted-foreground">{t('description')}</p>
        {preview.isPending ? (
          <p role="status" className="text-xs text-muted-foreground">
            {t('loading')}
          </p>
        ) : preview.isError ? (
          <p role="status" className="text-xs text-muted-foreground">
            {t('error')}
          </p>
        ) : preview.data.prompt ? (
          <pre
            data-testid="tool-manifest-preview-prompt"
            className="max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-xs"
          >
            {preview.data.prompt}
          </pre>
        ) : (
          <p className="text-xs text-muted-foreground">{t('empty')}</p>
        )}
      </div>
    </details>
  )
}
