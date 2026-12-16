'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { ChevronDownIcon, ChevronRightIcon, InfoIcon, MaximizeIcon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ToolManifestPreviewBox } from './tool-manifest-preview'

export interface ToolManifestSettings {
  agentId: string
  savedSystemPrompt: string
}

interface SectionInstructionsProps {
  systemPrompt: string
  onSystemPromptChange: (v: string) => void
  toolManifest?: ToolManifestSettings
}

const SAVED_TOOL_SECTION = '## Tool Guidelines'

export function SectionInstructions({
  systemPrompt,
  onSystemPromptChange,
  toolManifest,
}: SectionInstructionsProps) {
  const t = useTranslations('agent.settings')
  const [open, setOpen] = useState(true)
  const [fullscreen, setFullscreen] = useState(false)

  const count = systemPrompt.length

  return (
    <div className="flex min-h-fit flex-1 flex-col gap-2 rounded-lg border p-3">
      <div className="flex items-center justify-between">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="flex items-center gap-1 text-sm font-medium"
        >
          {open ? (
            <ChevronDownIcon className="size-4 text-muted-foreground" />
          ) : (
            <ChevronRightIcon className="size-4 text-muted-foreground" />
          )}
          {t('instruction')}
        </button>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={() => setFullscreen(true)}
          aria-label={t('instructionFullscreen')}
        >
          <MaximizeIcon className="size-4" />
        </Button>
      </div>

      {open && (
        <div className="flex min-h-0 flex-1 flex-col gap-1.5">
          <Textarea
            value={systemPrompt}
            onChange={(e) => onSystemPromptChange(e.target.value)}
            className="min-h-52 flex-1 resize-none font-mono text-xs shadow-none [field-sizing:fixed] focus-visible:border-input focus-visible:ring-offset-0"
            placeholder={t('instructionPlaceholder')}
          />
          <div className="text-right text-xs text-muted-foreground">
            {t('characterCount', { count })}
          </div>
          {toolManifest?.savedSystemPrompt.includes(SAVED_TOOL_SECTION) ? (
            <p
              role="note"
              data-testid="tool-manifest-notice"
              className="flex items-start gap-1 text-xs leading-5 text-muted-foreground break-keep text-pretty"
            >
              <InfoIcon className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              <span>{t('toolManifestNotice')}</span>
            </p>
          ) : null}
          {toolManifest ? <ToolManifestPreviewBox agentId={toolManifest.agentId} /> : null}
        </div>
      )}

      <DialogShell open={fullscreen} onOpenChange={setFullscreen} size="console" height="tall">
        <DialogShell.Header title={t('instruction')} />
        <DialogShell.Body className="flex flex-col">
          <Textarea
            value={systemPrompt}
            onChange={(e) => onSystemPromptChange(e.target.value)}
            className="min-h-0 flex-1 resize-none font-mono text-xs shadow-none [field-sizing:fixed] focus-visible:border-input focus-visible:ring-offset-0"
            placeholder={t('instructionPlaceholder')}
          />
          <div className="mt-2 text-right text-xs text-muted-foreground">
            {t('characterCount', { count })}
          </div>
        </DialogShell.Body>
      </DialogShell>
    </div>
  )
}
